"""Load data/<slug>/league_history.json into the database. Idempotent.

    python manage.py seed_from_json
    python manage.py seed_from_json --league ridgeline --reset

Computed numbers come from here; narrative content (bios, recaps, rules, award
overrides) is never touched by a re-run, so re-seeding after a season is safe.
`--reset` drops the computed rows only.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ... import league_config
from ...identity import Resolver
from ...ingest.base import repair_mojibake
from ...models import (
    Award,
    DraftPick,
    League,
    Matchup,
    Owner,
    Recap,
    RosterSpot,
    Season,
    TeamSeason,
)

# Lineups pulled before the ESPN position-id fix read each player's position
# through the lineup-slot table, so QB came out as "TQB", WR as "RB/WR", TE as
# "WR" and K as "WR/TE". "TQB", "RB/WR" and "WR/TE" are never a player's own
# position, so a season holding any of them was read that way throughout and is
# translated back whole -- including "WR", which in such a season means TE.
SLOT_LABEL_FIX = {"TQB": "QB", "RB/WR": "WR", "WR": "TE", "WR/TE": "K"}
SLOT_ONLY_LABELS = {"TQB", "RB/WR", "WR/TE"}


def repair_positions(season_data: dict) -> int:
    """Fix a season's slot-labelled positions in place. Returns how many changed."""
    slots = [
        p
        for td in season_data.get("teams") or []
        for week_slots in (td.get("rosters") or {}).values()
        for p in week_slots
    ]
    if not any(p.get("position") in SLOT_ONLY_LABELS for p in slots):
        return 0
    changed = 0
    for p in slots:
        fixed = SLOT_LABEL_FIX.get(p.get("position"))
        if fixed:
            p["position"] = fixed
            changed += 1
    return changed


class Command(BaseCommand):
    help = "Seed the database from the generated league history JSON."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument(
            "--refresh-names",
            action="store_true",
            help="Re-apply resolved names, overwriting names edited in the admin.",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete computed rows (seasons, teams, matchups) before loading.",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)
        path = league_config.history_path(cfg)
        if not path.exists():
            raise CommandError(f"{path} not found. Run `manage.py refresh_espn` first.")

        data = json.loads(path.read_text())
        seasons_data = sorted(data["seasons"], key=lambda s: s["year"])

        league, _ = League.objects.update_or_create(
            slug=cfg["slug"],
            defaults={
                "name": cfg["name"],
                "short_name": cfg.get("short_name", ""),
                "tagline": cfg.get("tagline", ""),
                "provider": cfg["provider"],
                "external_id": str(cfg["external_id"]),
                "first_season": min(s["year"] for s in seasons_data),
                "last_season": cfg["last_season"],
                "current_season": cfg.get("current_season"),
            },
        )

        if opts["reset"]:
            Season.objects.filter(league=league).delete()

        # Platforms drop the owner when a manager leaves, orphaning the roster
        # and losing that season from their record. The config can adopt it back.
        roster_owners = {
            k: v
            for k, v in ((cfg.get("identity") or {}).get("roster_owners") or {}).items()
            if not k.startswith("_") and v
        }
        for sd in seasons_data:
            for td in sd["teams"]:
                key = f"{sd['year']}:{td['team_id']}"
                if key in roster_owners and not (td.get("owners") or []):
                    td["owners"] = [
                        {"uid": roster_owners[key], "display_name": "", "first_name": "", "last_name": ""}
                    ]

        # -- people ------------------------------------------------------
        people, uid_to_key = Resolver(cfg).resolve(seasons_data)
        current_year = league.current_season

        owners: dict[str, Owner] = {}
        for key, person in people.items():
            owner, created = Owner.objects.get_or_create(
                league=league, uid=key, defaults={"display_name": person.display_name}
            )
            owner.display_name = person.display_name
            owner.aliases = person.handles
            owner.is_manager = person.is_manager
            owner.is_active = bool(current_year and current_year in person.primary_years)
            if not owner.avatar_url:
                owner.avatar_url = person.avatar_url
            # A name spelled out in the league config is explicit and always wins.
            # Otherwise the resolved name only fills a blank or a machine-set one,
            # so a correction typed into the admin survives a re-seed.
            if (
                person.name_is_override
                or opts["refresh_names"]
                or not owner.real_name
                or owner.real_name == owner.display_name
            ):
                owner.real_name = person.real_name
            owner.save()
            owners[key] = owner

        # Old accounts fold into the canonical person. Move their rows across
        # first -- deleting outright would cascade away team seasons and recaps.
        for uid, key in uid_to_key.items():
            if uid == key:
                continue
            stale = Owner.objects.filter(league=league, uid=uid).first()
            if stale is None:
                continue
            canonical = owners[key]
            TeamSeason.objects.filter(owner=stale).update(owner=canonical)
            Recap.objects.filter(owner=stale).update(owner=canonical)
            Award.objects.filter(recipient=stale).update(recipient=canonical)
            for field in ("champion", "runner_up", "last_place", "best_regular_season"):
                Season.objects.filter(**{field: stale}).update(**{field: canonical})
            stale.delete()

        # -- seasons, teams, matchups ------------------------------------
        stats = {"seasons": 0, "teams": 0, "matchups": 0, "skipped_teams": 0,
                 "roster_spots": 0, "draft_picks": 0}

        drafts = []
        for sd in seasons_data:
            year = sd["year"]
            played = bool(sd["matchups"])
            repair_positions(sd)
            season, _ = Season.objects.update_or_create(
                league=league,
                year=year,
                defaults={
                    "league_name": cfg.get("former_names", {}).get(str(year))
                    or sd.get("league_name")
                    or cfg["name"],
                    "team_count": sd["team_count"],
                    "reg_season_weeks": sd["reg_season_weeks"],
                    "playoff_team_count": sd["playoff_team_count"],
                    "divisions": sd["divisions"],
                    "draft_type": sd.get("draft_type") or "",
                    "draft_rounds": sd.get("draft_rounds") or 0,
                    "is_complete": played and year != current_year,
                },
            )
            stats["seasons"] += 1

            teams_by_ext: dict[int, TeamSeason] = {}
            for td in sd["teams"]:
                td["name"] = repair_mojibake(td["name"])
                owner_uids = [o["uid"] for o in (td.get("owners") or []) if o.get("uid")]
                if not owner_uids:
                    stats["skipped_teams"] += 1
                    self.stdout.write(
                        self.style.WARNING(
                            f"  {year}: team '{td['name']}' has no owner on record — skipped"
                        )
                    )
                    continue

                primary = owners[uid_to_key[owner_uids[0]]]
                team, _ = TeamSeason.objects.update_or_create(
                    season=season,
                    external_team_id=td["team_id"],
                    defaults={
                        "owner": primary,
                        "team_name": td["name"],
                        "abbrev": td["abbrev"],
                        "logo_url": td["logo_url"][:500],
                        "wins": td["wins"],
                        "losses": td["losses"],
                        "ties": td["ties"],
                        "points_for": td["points_for"],
                        "points_against": td["points_against"],
                        # Sleeper hands back a full 1..N ordering for a season
                        # that hasn't kicked off — it's roster order, not a
                        # standing. Ranking a team before anyone has played
                        # would crown a champion in a season with no games.
                        "regular_standing": td["regular_standing"] if played else 0,
                        "final_standing": td["final_standing"] if played else 0,
                        "division_name": td["division_name"],
                    },
                )
                team.co_owners.set(
                    [owners[uid_to_key[u]] for u in owner_uids[1:] if u in uid_to_key]
                )
                teams_by_ext[td["team_id"]] = team
                stats["teams"] += 1

                RosterSpot.objects.filter(team_season=team).delete()
                rows = [
                    RosterSpot(
                        team_season=team,
                        week=int(week),
                        slot=p["slot"],
                        position=p["position"],
                        player_name=p["player_name"],
                        pro_team=p["pro_team"],
                        points=p["points"],
                        projected=p["projected"],
                        is_starter=p["slot"] not in ("BE", "IR", "ER"),
                        sort_order=i,
                    )
                    for week, slots in (td.get("rosters") or {}).items()
                    for i, p in enumerate(slots)
                ]
                if rows:
                    RosterSpot.objects.bulk_create(rows)
                    stats["roster_spots"] += len(rows)

                if year == current_year:
                    primary.current_team_name = td["name"]
                    primary.current_division = td["division_name"]
                    primary.save(update_fields=["current_team_name", "current_division"])

            Matchup.objects.filter(season=season).delete()
            Matchup.objects.bulk_create(
                [
                    Matchup(
                        season=season,
                        week=m["week"],
                        home=teams_by_ext[m["home_team_id"]],
                        away=teams_by_ext[m["away_team_id"]],
                        home_score=m["home_score"],
                        away_score=m["away_score"],
                        is_playoff=m["is_playoff"],
                    )
                    for m in sd["matchups"]
                    if m["home_team_id"] in teams_by_ext and m["away_team_id"] in teams_by_ext
                ]
            )
            stats["matchups"] += Matchup.objects.filter(season=season).count()
            drafts.append((season, sd, teams_by_ext))

            if played and cfg.get("place_non_playoff_by_regular_season"):
                self._place_by_regular_season(
                    season, self._tiebreak_for(cfg, year)
                )
            self._set_season_honors(season, played)

        # Drafts last: a pick's position is backfilled from the lineups, and
        # every season's lineups must be the freshly seeded ones by then.
        for season, sd, teams_by_ext in drafts:
            stats["draft_picks"] += self._seed_draft(season, sd, teams_by_ext)

        self.stdout.write(
            self.style.SUCCESS(
                f"{league.name}: {len(people)} people "
                f"({sum(1 for p in people.values() if p.is_manager)} managers), "
                f"{stats['seasons']} seasons, {stats['teams']} team-seasons, "
                f"{stats['matchups']} matchups, {stats['roster_spots']} roster spots"
                + (f", {stats['skipped_teams']} ownerless teams skipped" if stats["skipped_teams"] else "")
            )
        )

    @staticmethod
    def _tiebreak_for(cfg: dict, year: int) -> str:
        """The tiebreak rule in force for one season.

        Leagues change their own rules. `non_playoff_tiebreak` is either a bare
        string for every year, or a mapping of year to rule with a `default`
        for the rest -- a league might break ties head-to-head one year and
        switch to points for the next.
        """
        rule = cfg.get("non_playoff_tiebreak", "head_to_head")
        if isinstance(rule, str):
            return rule
        return rule.get(str(year)) or rule.get("default") or "head_to_head"

    @staticmethod
    def _place_by_regular_season(season: Season, tiebreak: str = "head_to_head"):
        """Miss the playoffs and your placing is your regular season, full stop.

        Some leagues run a consolation bracket but don't let it decide the wall
        of shame — finishing last is about the weeks everyone played, not a few
        games between teams already knocked out. Playoff teams keep the placing
        the bracket gave them; everyone else is re-sorted by record and then by
        the league's own tiebreak, which differs by house rule:

        * `head_to_head` — the tied teams' results against each other, then
          regular-season points for.
        * `points_for` — regular-season points for, straight up.

        Either way the points are regular-season only. A team's stored
        `points_for` includes whatever it scored in consolation games, which is
        exactly the thing this placing is meant to ignore.
        """
        teams = list(season.team_seasons.select_related("owner"))
        cut = season.playoff_team_count or 0
        if not cut or not teams:
            return
        made = [t for t in teams if t.regular_standing and t.regular_standing <= cut]
        missed = [t for t in teams if t not in made]
        if not missed:
            return

        beat: dict[tuple[int, int], int] = {}
        scored: dict[int, float] = {t.pk: 0.0 for t in missed}
        for m in Matchup.objects.filter(season=season, is_playoff=False):
            for team_id, points in ((m.home_id, m.home_score), (m.away_id, m.away_score)):
                if team_id in scored:
                    scored[team_id] += points
            if m.home_score == m.away_score:
                continue
            win, lose = (
                (m.home_id, m.away_id) if m.home_score > m.away_score
                else (m.away_id, m.home_id)
            )
            beat[(win, lose)] = beat.get((win, lose), 0) + 1

        def h2h(team, group) -> int:
            """Wins minus losses against the teams actually tied with this one.

            Head-to-head only means anything between the tied teams — counting
            games against everyone else would just re-measure the record that
            already separated them.
            """
            return sum(
                beat.get((team.pk, other.pk), 0) - beat.get((other.pk, team.pk), 0)
                for other in group
                if other.pk != team.pk
            )

        by_record: dict[float, list[TeamSeason]] = {}
        for team in missed:
            by_record.setdefault(team.wins + 0.5 * team.ties, []).append(team)

        missed = []
        for wins in sorted(by_record, reverse=True):
            tied = by_record[wins]
            if tiebreak == "head_to_head":
                # Score the group *before* sorting it. `list.sort` empties the
                # list while it computes keys, so a key function that reads the
                # same list sees nothing and every team ties at zero.
                head = {t.pk: h2h(t, tied) for t in tied}
                key = lambda t: (-head[t.pk], -scored[t.pk])  # noqa: E731
            else:
                key = lambda t: -scored[t.pk]  # noqa: E731
            missed.extend(sorted(tied, key=key))

        made.sort(key=lambda t: t.final_standing or 99)

        for rank, team in enumerate(made + missed, start=1):
            if team.final_standing != rank:
                TeamSeason.objects.filter(pk=team.pk).update(final_standing=rank)

    @staticmethod
    def _set_season_honors(season: Season, played: bool):
        """Champion / runner-up / last place / best regular season, from standings."""
        if not played:
            Season.objects.filter(pk=season.pk).update(
                champion=None, runner_up=None, last_place=None, best_regular_season=None
            )
            return

        teams = list(season.team_seasons.select_related("owner"))
        if not teams:
            return

        def by_final(rank):
            return next((t.owner for t in teams if t.final_standing == rank), None)

        best_reg = sorted(
            teams,
            key=lambda t: (-(t.wins + 0.5 * t.ties), -t.points_for),
        )[0]

        Season.objects.filter(pk=season.pk).update(
            champion=by_final(1),
            runner_up=by_final(2),
            last_place=by_final(max(t.final_standing for t in teams)),
            best_regular_season=best_reg.owner,
        )

    @staticmethod
    def _seed_draft(season, sd: dict, teams_by_ext: dict) -> int:
        """Load the season's draft board.

        ESPN serves no position on a pick, so it's backfilled from the lineups
        already stored for this league -- a drafted player who took the field
        in any season has one. Players who never appeared keep a blank position
        rather than a guessed one.
        """
        picks = sd.get("draft") or []
        DraftPick.objects.filter(season=season).delete()
        if not picks:
            return 0

        # Prefer the draft's own season (a player's team and even position can
        # change), then the nearest season that has him.
        known: dict[str, tuple[int, str, str]] = {}
        if any(not p.get("position") for p in picks):
            for year, name, position, pro in RosterSpot.objects.filter(
                team_season__season__league_id=season.league_id
            ).values_list("team_season__season__year", "player_name", "position", "pro_team"):
                gap = abs(year - season.year)
                if name and position and (name not in known or gap < known[name][0]):
                    known[name] = (gap, position, pro)

        rows = []
        for p in picks:
            team = teams_by_ext.get(p["team_id"])
            if team is None:
                continue
            position, pro = p.get("position") or "", p.get("pro_team") or ""
            if not position and p["player_name"] in known:
                _, position, pro = known[p["player_name"]]
            rows.append(
                DraftPick(
                    season=season,
                    team_season=team,
                    overall=p["overall"],
                    round_num=p["round_num"],
                    slot=p["slot"],
                    player_name=p["player_name"],
                    position=position,
                    pro_team=pro,
                    bid_amount=p.get("bid_amount") or 0,
                    is_keeper=bool(p.get("is_keeper")),
                )
            )
        DraftPick.objects.bulk_create(rows)
        return len(rows)
