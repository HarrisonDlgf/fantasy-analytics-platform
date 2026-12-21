"""Draft season and per-team recaps with Claude, for editing in the admin.

    python manage.py draft_recaps --year 2025
    python manage.py draft_recaps                      # every completed season
    python manage.py draft_recaps --model claude-sonnet-5
    python manage.py draft_recaps --year 2025 --overwrite --sleep 3

Output lands in `Recap` rows flagged `is_ai_generated`. Re-running skips recaps
that already exist unless `--overwrite` is passed, so a hand-edited recap is
never silently replaced by a fresh draft -- and an interrupted run resumes where
it stopped.

This is a management command, never a view. The site serves recaps out of the
database as ordinary text, so a visitor cannot reach the API or spend anything;
the key is read from the environment here and nowhere else.

Every number in the prompt comes from `stats.py` — the model writes prose about
figures it is given, it does not compute them.
"""

from __future__ import annotations

import os
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ... import league_config, stats
from ...models import League, Recap, Season

# Recap drafting is a straightforward generation job over facts we hand the
# model, so it runs on the cheapest tier by default. Pass --model to move up if
# the prose reads flat. Capabilities differ by tier and sending an unsupported
# parameter is a 400, so each model declares what it accepts.
DEFAULT_MODEL = "claude-haiku-4-5"

MODEL_PROFILES = {
    "claude-haiku-4-5": {"thinking": False, "effort": False, "cache_min_tokens": 4096},
    "claude-sonnet-5": {"thinking": True, "effort": True, "cache_min_tokens": 1024},
    "claude-opus-5": {"thinking": True, "effort": True, "cache_min_tokens": 512},
}

SYSTEM = """You write recaps for a fantasy football league's history website.

Voice: a beat writer who has covered this league for years and likes the people \
in it. Dry, specific, willing to needle. Never breathless, never a press release.

Hard rules:
- Use only the numbers you are given. Never invent a score, a player, a trade, \
or a moment. If you don't have a detail, write around it.
- Refer to managers by the names given. Team names are fair game for jokes.
- No headings, no bullet lists, no emoji. Plain paragraphs of markdown.
- The last-place finisher gets roasted. The champion gets credit but not a coronation.
"""


class Command(BaseCommand):
    help = "Draft AI season and per-team recaps (editable afterwards in the admin)."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument(
            "--year", type=int, default=None, help="Omit to draft every completed season."
        )
        parser.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(MODEL_PROFILES))
        parser.add_argument("--overwrite", action="store_true")
        parser.add_argument("--season-only", action="store_true")
        parser.add_argument("--teams-only", action="store_true")
        parser.add_argument(
            "--sleep",
            type=float,
            default=1.5,
            help="Seconds to wait between calls. Keeps a long run under the rate limit.",
        )
        parser.add_argument(
            "--max-retries",
            type=int,
            default=8,
            help="SDK retries per call. It honours the API's retry-after on 429s.",
        )

    def handle(self, *args, **opts):
        try:
            import anthropic
        except ImportError as exc:
            raise CommandError("pip install anthropic") from exc

        if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
            raise CommandError(
                "No Anthropic credentials found. Set ANTHROPIC_API_KEY in .env, "
                "or run `ant auth login`."
            )

        slug = opts["league"] or settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)
        league = League.objects.get(slug=cfg["slug"])

        if opts["year"]:
            seasons = list(Season.objects.filter(league=league, year=opts["year"]))
            if not seasons:
                raise CommandError(f"No {opts['year']} season for {league.name}.")
        else:
            seasons = list(league.seasons.filter(is_complete=True).order_by("year"))

        self.model = opts["model"]
        self.profile = MODEL_PROFILES[self.model]
        self.sleep = max(0.0, opts["sleep"])
        self.anthropic = anthropic
        # The SDK backs off exponentially and honours `retry-after` on a 429, so
        # a rate limit costs time rather than a failed run.
        client = anthropic.Anthropic(max_retries=opts["max_retries"])

        self.stdout.write(
            f"{league.name} · model {self.model} · "
            f"{len(seasons)} season(s) · {self.sleep}s between calls"
        )

        for season in seasons:
            self.stdout.write(self.style.HTTP_INFO(f"\n{season.year}"))
            context = self._league_context(league, season)
            if not opts["teams_only"]:
                self._draft(client, context, season, None, opts["overwrite"])
            if not opts["season_only"]:
                for team in stats.season_standings(season):
                    self._draft(client, context, season, team, opts["overwrite"])

    # -- prompt building -------------------------------------------------

    def _league_context(self, league: League, season: Season) -> str:
        """Stable, shared across every recap in the run — cached by the API."""
        lines = [
            f"LEAGUE: {league.name}, founded {league.first_season}. "
            f"{season.team_count} teams, {season.reg_season_weeks}-week regular season, "
            f"{season.playoff_team_count} playoff teams.",
            "",
            "CHAMPIONS BY YEAR:",
        ]
        for s in league.seasons.filter(is_complete=True).order_by("year"):
            lines.append(
                f"  {s.year}: {s.champion.name if s.champion else '?'}"
                f" (last: {s.last_place.name if s.last_place else '?'})"
            )

        lines += ["", "ALL-TIME RECORDS:"]
        for r in stats.all_time_records(league):
            lines.append(
                f"  {r.owner.name}: {r.seasons} seasons, {r.record} ({r.win_pct}%), "
                f"{r.titles} titles, {r.ppg} ppg, avg finish {r.avg_finish}"
            )

        lines += ["", f"{season.year} FINAL STANDINGS:"]
        for t in stats.season_standings(season):
            lines.append(
                f"  {t.final_standing}. {t.owner.name} — \"{t.team_name}\" "
                f"{t.record}, {t.points_for:.1f} PF / {t.points_against:.1f} PA"
            )

        extremes = stats.season_extremes(season)
        if extremes.get("high_game"):
            g = extremes["high_game"]
            lines.append(
                f"\nHIGHEST WEEK: {g['owner'].name} scored {g['score']:.1f} in week {g['week']}."
            )
        if extremes.get("blowout"):
            g = extremes["blowout"]
            lines.append(
                f"BIGGEST BLOWOUT: {g['winner'].owner.name} beat {g['loser'].owner.name} "
                f"{g['win_score']:.1f}-{g['lose_score']:.1f} in week {g['week']}."
            )
        if extremes.get("nail_biter"):
            g = extremes["nail_biter"]
            lines.append(
                f"CLOSEST GAME: {g['winner'].owner.name} over {g['loser'].owner.name} "
                f"by {g['margin']:.2f} in week {g['week']}."
            )
        return "\n".join(lines)

    def _task(self, season: Season, team) -> str:
        if team is None:
            return (
                f"Write the {season.year} season recap for the whole league: "
                "how the season turned, who ran it, who collapsed, how the title was won. "
                "Four to six paragraphs."
            )

        history = "\n".join(
            f"  {t.season.year}: \"{t.team_name}\" {t.record}, finished {t.final_standing}"
            for t in team.owner.team_seasons.select_related("season").order_by("season__year")
        )
        games = "\n".join(
            f"  wk {m.week}: {'W' if own > opp else 'L'} {own:.1f}-{opp:.1f} vs {other.owner.name}"
            for m, own, opp, other in _team_games(season, team)
        )
        return (
            f"Write the {season.year} recap for {team.owner.name}, who managed "
            f'"{team.team_name}" and finished {team.final_standing} at {team.record} '
            f"({team.points_for:.1f} points for, {team.points_against:.1f} against).\n\n"
            f"THEIR SEASON, WEEK BY WEEK:\n{games}\n\n"
            f"THEIR FULL HISTORY IN THIS LEAGUE:\n{history}\n\n"
            "Two or three paragraphs. Ground it in the weeks above."
        )

    # -- generation ------------------------------------------------------

    def _draft(self, client, context: str, season: Season, team, overwrite: bool):
        owner = team.owner if team else None
        label = owner.name if owner else "season"

        existing = Recap.objects.filter(season=season, owner=owner).first()
        if existing and not overwrite:
            self.stdout.write(f"  {label}: already written, skipping")
            return

        system = [{"type": "text", "text": SYSTEM}]
        context_block = {"type": "text", "text": context}
        # The league context repeats for every recap in a season, so cache it --
        # but only where the prefix can clear the model's minimum. Below that a
        # breakpoint silently does nothing, so don't imply a saving that isn't
        # there.
        if len(context) / 4 >= self.profile["cache_min_tokens"]:
            context_block["cache_control"] = {"type": "ephemeral"}
        system.append(context_block)

        params = {
            "model": self.model,
            "max_tokens": 8000,
            "system": system,
            "messages": [{"role": "user", "content": self._task(season, team)}],
        }
        if self.profile["thinking"]:
            params["thinking"] = {"type": "adaptive"}
        if self.profile["effort"]:
            params["output_config"] = {"effort": "medium"}

        try:
            with client.messages.stream(**params) as stream:
                message = stream.get_final_message()
        except self.anthropic.RateLimitError:
            self.stdout.write(
                self.style.ERROR(
                    f"  {label}: still rate limited after retries. "
                    "Re-run later — finished recaps are skipped, so it resumes."
                )
            )
            raise CommandError("rate limited")
        except self.anthropic.APIStatusError as exc:
            detail = getattr(exc, "message", "") or str(exc)
            self.stdout.write(self.style.ERROR(f"  {label}: {exc.status_code} — {detail}"))
            # A billing or auth problem hits every subsequent call identically;
            # stop rather than burning through the whole league to say so 170
            # times.
            if exc.status_code in (400, 401, 403) and (
                "credit" in detail.lower()
                or "billing" in detail.lower()
                or exc.status_code in (401, 403)
            ):
                raise CommandError(
                    "Stopping — this affects every call. Recaps already written are kept, "
                    "so re-run once it's resolved and it picks up where it left off."
                ) from exc
            return

        if message.stop_reason == "refusal":
            self.stdout.write(self.style.WARNING(f"  {label}: declined, skipped"))
            return

        body = "\n".join(b.text for b in message.content if b.type == "text").strip()
        if not body:
            self.stdout.write(self.style.WARNING(f"  {label}: empty response, skipped"))
            return

        Recap.objects.update_or_create(
            season=season,
            owner=owner,
            defaults={
                "body_markdown": body,
                "is_ai_generated": True,
                "edited_at": timezone.now(),
            },
        )
        cached = getattr(message.usage, "cache_read_input_tokens", 0) or 0
        self.stdout.write(
            self.style.SUCCESS(
                f"  {label}: {len(body)} chars "
                f"({message.usage.input_tokens} in / {message.usage.output_tokens} out"
                + (f", {cached} cached" if cached else "")
                + ")"
            )
        )
        if self.sleep:
            time.sleep(self.sleep)


def _team_games(season: Season, team):
    """(matchup, own score, opponent score, opponent team) in week order."""
    out = []
    for m in season.matchups.select_related("home", "away", "home__owner", "away__owner"):
        if m.home_id == team.pk:
            out.append((m, m.home_score, m.away_score, m.away))
        elif m.away_id == team.pk:
            out.append((m, m.away_score, m.home_score, m.home))
    out.sort(key=lambda row: row[0].week)
    return out
