"""Write season and team recaps from the data alone -- no language model.

    python manage.py write_recaps
    python manage.py write_recaps --league nightowl --overwrite

`draft_recaps` asks Claude for prose and needs an API key; this command needs
nothing but the database. Every sentence is a template filled with numbers from
`stats.py` and the season models: the title run, the regular season, how the
playoff race moved, who the schedule helped, and the single-game records.

It fills only seasons and teams that have no recap yet, so hand-edited or
Claude-drafted recaps are left alone unless `--overwrite` is passed. Names are
Markdown-escaped, because the recap is rendered as Markdown and a team called
`*Best*` shouldn't turn bold.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config, stats
from ...models import League, Recap, Season

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~])")


def esc(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text or "")


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def record(t) -> str:
    return f"{t.wins}–{t.losses}" + (f"–{t.ties}" if t.ties else "")


def pts(x: float) -> str:
    return f"{x:.1f}"


def a(word: str) -> str:
    """'a 9–5 season', 'an 11–2 season', 'an 8th seed'."""
    return ("an " if re.match(r"8|1[18](\D|$)|[aeio]", word) else "a ") + word


class Command(BaseCommand):
    help = "Write template-based season and team recaps from the data."

    def add_arguments(self, parser):
        parser.add_argument("--league", default="", help="League slug (default: ACTIVE_LEAGUE).")
        parser.add_argument("--overwrite", action="store_true", help="Replace existing recaps too.")

    def handle(self, *args, **opts):
        cfg = league_config.load(opts["league"] or settings.ACTIVE_LEAGUE)
        league = League.objects.filter(slug=cfg["slug"]).first()
        if league is None:
            raise CommandError("Seed the league first: python manage.py seed_from_json")
        stats.clear_caches()
        written = kept = 0
        for season in league.seasons.filter(is_complete=True).order_by("year"):
            teams = list(season.team_seasons.select_related("owner"))
            if not teams or not any(t.wins or t.losses for t in teams):
                continue
            items = [(None, *self.season_recap(season, teams))]
            items += [(t.owner, *self.team_recap(season, teams, t)) for t in teams if t.owner.is_manager]
            for owner, headline, body in items:
                existing = Recap.objects.filter(season=season, owner=owner).first()
                if existing and not opts["overwrite"]:
                    kept += 1
                    continue
                Recap.objects.update_or_create(
                    season=season, owner=owner,
                    defaults={"headline": headline, "body_markdown": body, "is_ai_generated": False},
                )
                written += 1
        self.stdout.write(self.style.SUCCESS(f"{league.name}: {written} recaps written, {kept} left alone"))

    # ----------------------------------------------------------------- season
    def season_recap(self, season: Season, teams) -> tuple[str, str]:
        by_seed = sorted(teams, key=lambda t: t.regular_standing or 99)
        champ = next((t for t in teams if t.final_standing == 1), None)
        runner = next((t for t in teams if t.final_standing == 2), None)
        odds = stats.season_odds(season)
        luck = stats.season_luck(season)
        ext = stats.season_extremes(season)
        title_odds = {r["team"].pk: r["title"] for r in (odds or {}).get("rows", [])}
        paras = []

        if champ:
            headline = f"{champ.owner.name} wins the {season.year} title"
            if champ.regular_standing and champ.regular_standing > 1:
                headline += f" from the {ordinal(champ.regular_standing)} seed"
            final = self._final(season, champ)
            line = (f"**{esc(champ.owner.name)}** ({esc(champ.team_name)}) won the championship after "
                    f"{a(record(champ))} regular season as the {ordinal(champ.regular_standing or 0)} seed")
            if final and runner:
                line += (f", beating **{esc(runner.owner.name)}** {pts(final['winner_score'])}–"
                         f"{pts(final['loser_score'])} in the final")
            line += "."
            if champ.pk in title_odds:
                favorite = max((odds or {}).get("rows", []), key=lambda r: r["title"], default=None)
                line += f" Entering the bracket the simulator gave them {a(f'{title_odds[champ.pk]:.0f}%')} title chance"
                if favorite and favorite["team"].pk != champ.pk:
                    line += (f"; the favorite was {esc(favorite['owner'].name)} at "
                             f"{favorite['title']:.0f}%")
                line += "."
            paras.append(line)
        else:
            headline = f"The {season.year} season"

        top = by_seed[0]
        most = ext.get("most_points")
        line = f"{esc(top.owner.name)} took the top seed at {record(top)}"
        if most and most.pk != top.pk:
            line += f", while {esc(most.owner.name)} scored the most points ({pts(most.points_for)})"
        elif most:
            line += f" and also led the league in points ({pts(most.points_for)})"
        last = by_seed[-1]
        line += f". {esc(last.owner.name)} finished last in the regular season at {record(last)}."
        paras.append(line)

        if odds and odds.get("swings"):
            s = odds["swings"][0]
            verb = "beat" if s["won"] else "lost to"
            paras.append(
                f"The biggest swing in the playoff race came in week {s['week']}, when "
                f"{esc(s['owner'].name)} {verb} {esc(s['opponent'].name)} {pts(s['score'])}–{pts(s['opp_score'])} "
                + (f"and it knocked them out of the playoffs after they had been at {s['before']}%."
                   if s["after"] == 0 else
                   f"and their playoff odds moved from {s['before']}% to {s['after']}%.")
            )

        if luck:
            lucky, unlucky = luck[0], luck[-1]
            if lucky["luck"] >= 1 or unlucky["luck"] <= -1:
                paras.append(
                    f"On luck: {esc(lucky['owner'].name)} won {lucky['wins']:g} games on "
                    f"{lucky['expected']:.1f} expected wins ({lucky['luck']:+.1f}), and "
                    f"{esc(unlucky['owner'].name)} won {unlucky['wins']:g} on {unlucky['expected']:.1f} "
                    f"({unlucky['luck']:+.1f})."
                )

        bits = []
        if ext.get("high_game"):
            g = ext["high_game"]
            bits.append(f"high score: {esc(g['owner'].name)}, {pts(g['score'])} in week {g['week']}")
        if ext.get("blowout"):
            g = ext["blowout"]
            bits.append(f"biggest win: {esc(g['winner'].owner.name)} over {esc(g['loser'].owner.name)} "
                        f"by {pts(g['margin'])} in week {g['week']}")
        if ext.get("nail_biter"):
            g = ext["nail_biter"]
            bits.append(f"closest game: {esc(g['winner'].owner.name)} over {esc(g['loser'].owner.name)} "
                        f"by {pts(g['margin'])} in week {g['week']}")
        if bits:
            paras.append("Records of the year: " + "; ".join(bits) + ".")
        return headline, "\n\n".join(paras)

    # ------------------------------------------------------------------- team
    def team_recap(self, season: Season, teams, t) -> tuple[str, str]:
        odds = stats.season_odds(season)
        luck = {r["team"].pk: r for r in stats.season_luck(season)}
        pf_rank = 1 + sum(1 for x in teams if x.points_for > t.points_for)
        made = bool(t.regular_standing and season.playoff_team_count and t.regular_standing <= season.playoff_team_count)
        place = ordinal(t.final_standing) if t.final_standing else "—"
        headline = f"{ordinal(t.regular_standing)} seed · finished {place}" if t.regular_standing else f"Finished {place}"

        line = (f"{esc(t.team_name)} went {record(t)} and scored {pts(t.points_for)} points, "
                f"{ordinal(pf_rank)} of {len(teams)}.")
        r = luck.get(t.pk)
        if r:
            worth = (f"so the schedule was worth {r['luck']:+.1f} wins" if abs(r["luck"]) >= 0.05
                     else "so the schedule neither helped nor hurt")
            line += (f" Against the whole league every week they'd have won {r['expected']:.1f} games, "
                     f"{worth}; on other teams' schedules they "
                     f"would have won between {r['schedule_min']:g} and {r['schedule_max']:g}.")
        row = next((x for x in (odds or {}).get("rows", []) if x["team"].pk == t.pk), None)
        if t.final_standing == 1:
            line += " They won the title."
        elif made and row:
            title = f"{row['title']:.0f}%"
            line += f" They made the playoffs with {a(title)} title chance and finished {place}."
        elif made:
            line += f" They made the playoffs and finished {place}."
        else:
            line += " They missed the playoffs."
        return headline, line

    @staticmethod
    def _final(season: Season, champ) -> dict | None:
        rounds = stats.playoff_bracket(season)
        if not rounds:
            return None
        for entry in rounds[-1]["entries"]:
            if entry.get("type") == "game" and entry.get("winner") and entry["winner"].pk == champ.pk:
                return entry
        return None
