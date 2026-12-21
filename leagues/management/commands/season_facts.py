"""Dump everything worth knowing about a season, for writing its recap.

    python manage.py season_facts --year 2019
    python manage.py season_facts                # every completed season

Exists so recaps get written from the database rather than from memory. Every
figure a recap cites should be traceable to a line of this output.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand

from ... import stats
from ...models import League, Matchup, RosterSpot, TeamSeason


class Command(BaseCommand):
    help = "Print the facts behind a season."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument("--year", type=int, default=None)

    def handle(self, *args, **opts):
        league = League.objects.get(slug=opts["league"] or settings.ACTIVE_LEAGUE)
        seasons = league.seasons.filter(is_complete=True).order_by("year")
        if opts["year"]:
            seasons = seasons.filter(year=opts["year"])

        for season in seasons:
            teams = stats.season_standings(season)
            by_pk = {t.pk: t for t in teams}
            out = self.stdout.write

            out(f"\n{'='*70}\n{season.year}  ({season.league_name})  "
                f"{season.team_count} teams · {season.reg_season_weeks}wk · "
                f"{season.playoff_team_count} playoff")

            out("\nSTANDINGS  fin  manager              team                  W-L    seed   PF     PA    diff")
            for t in teams:
                out(f"  {t.final_standing:>3}  {t.owner.name:<20} {t.team_name[:20]:<21} "
                    f"{t.record:<6} #{t.regular_standing:<4} {t.points_for:>6.1f} "
                    f"{t.points_against:>6.1f} {t.points_for - t.points_against:>+7.1f}")

            bracket = stats.playoff_bracket(season)
            if bracket:
                out("\nBRACKET")
                for rnd in bracket:
                    out(f"  {rnd['name']} (wk {rnd['week']})")
                    for e in rnd["entries"]:
                        if e["type"] == "bye":
                            out(f"     [{e['seed']}] {e['team'].owner.name} — bye")
                        else:
                            out(f"     ({e['winner_seed']}) {e['winner'].owner.name} "
                                f"{e['winner_score']:.1f} def ({e['loser_seed']}) "
                                f"{e['loser'].owner.name} {e['loser_score']:.1f}")

            sides = []
            for m in Matchup.objects.filter(season=season).select_related(
                "home__owner", "away__owner"
            ):
                sides.append((m.home_score, m.home, m.away, m.week, m.is_playoff))
                sides.append((m.away_score, m.away, m.home, m.week, m.is_playoff))

            out("\nHIGH WEEKS")
            for score, team, opp, week, po in sorted(sides, reverse=True, key=lambda x: x[0])[:5]:
                out(f"  {score:>6.1f}  {team.owner.name:<20} wk{week:<3}{' PO' if po else '   '} "
                    f"vs {opp.owner.name}")
            out("LOW WEEKS")
            live = [s for s in sides if s[0] > 0]
            for score, team, opp, week, po in sorted(live, key=lambda x: x[0])[:5]:
                out(f"  {score:>6.1f}  {team.owner.name:<20} wk{week:<3}{' PO' if po else '   '} "
                    f"vs {opp.owner.name}")

            games = [
                (abs(m.home_score - m.away_score), m)
                for m in Matchup.objects.filter(season=season).select_related(
                    "home__owner", "away__owner"
                )
            ]
            out("BLOWOUTS")
            for margin, m in sorted(games, reverse=True, key=lambda x: x[0])[:3]:
                hi, lo = ((m.home, m.away) if m.home_score >= m.away_score else (m.away, m.home))
                out(f"  {margin:>6.1f}  {hi.owner.name} {max(m.home_score, m.away_score):.1f} "
                    f"over {lo.owner.name} {min(m.home_score, m.away_score):.1f} wk{m.week}")
            out("CLOSEST")
            for margin, m in sorted([g for g in games if g[0] > 0], key=lambda x: x[0])[:3]:
                hi, lo = ((m.home, m.away) if m.home_score >= m.away_score else (m.away, m.home))
                out(f"  {margin:>6.2f}  {hi.owner.name} over {lo.owner.name} wk{m.week}")

            out("\nWEEK-BY-WEEK (top 4 finishers + last)")
            focus = teams[:4] + teams[-1:]
            for t in focus:
                row = []
                for m in Matchup.objects.filter(season=season).order_by("week"):
                    if m.home_id == t.pk:
                        row.append((m.week, m.home_score, m.away_score))
                    elif m.away_id == t.pk:
                        row.append((m.week, m.away_score, m.home_score))
                seq = " ".join(
                    f"{'W' if a > b else 'L' if a < b else 'T'}{a:.0f}" for _, a, b in row
                )
                out(f"  {t.owner.name:<20} {seq}")

            self._players(season, teams, by_pk, out)

            prev = league.seasons.filter(year=season.year - 1, is_complete=True).first()
            if prev:
                out("\nWHERE THEY FINISHED LAST YEAR")
                last = {
                    ts.owner_id: ts.final_standing
                    for ts in TeamSeason.objects.filter(season=prev)
                }
                for t in teams[:4] + teams[-2:]:
                    was = last.get(t.owner_id)
                    out(f"  {t.owner.name:<20} {season.year}: #{t.final_standing:<3} "
                        f"{season.year - 1}: {('#' + str(was)) if was else 'not in league'}")

    def _players(self, season, teams, by_pk, out):
        """Who actually did it — a recap that names nobody isn't a recap.

        Points only exist from 2018 on. For the years before that ESPN serves
        the lineups but no weekly stat lines, so this falls back to listing who
        was started rather than inventing production for them.
        """
        spots = list(
            RosterSpot.objects.filter(team_season__season=season, is_starter=True)
            .select_related("team_season__owner")
        )
        if not spots:
            return

        scored = [s for s in spots if s.points]
        if not scored:
            out("\nPLAYERS  (no per-player scoring this season — lineups only)")
            champ = next((t for t in teams if t.final_standing == 1), None)
            if champ:
                final_week = max(
                    (s.week for s in spots if s.team_season_id == champ.pk), default=None
                )
                lineup = [
                    s for s in spots
                    if s.team_season_id == champ.pk and s.week == final_week
                ]
                out(f"  {champ.owner.name}'s title-game lineup (wk {final_week}): "
                    + ", ".join(f"{s.player_name} ({s.slot})" for s in lineup))
            return

        out("\nPLAYERS — best single weeks by a started player")
        for s in sorted(scored, key=lambda s: -s.points)[:12]:
            out(f"  {s.points:>6.1f}  {s.player_name:<24} {s.position:<4} "
                f"wk{s.week:<3} {s.team_season.owner.name}")

        out("\nPLAYERS — most started-lineup points over the season")
        totals: dict[tuple[str, int], float] = {}
        starts: dict[tuple[str, int], int] = {}
        for s in scored:
            key = (s.player_name, s.team_season.owner_id)
            totals[key] = totals.get(key, 0.0) + s.points
            starts[key] = starts.get(key, 0) + 1
        owners = {t.owner_id: t.owner.name for t in teams}
        for (name, owner_id), pts in sorted(totals.items(), key=lambda kv: -kv[1])[:12]:
            out(f"  {pts:>7.1f}  {name:<24} {starts[(name, owner_id)]:>2} starts  "
                f"{owners.get(owner_id, '?')}")

        out("\nPLAYERS — the playoff games, winner's lineup then loser's")
        for rnd in stats.playoff_bracket(season) or []:
            for e in rnd["entries"]:
                if e["type"] == "bye":
                    continue
                out(f"  {rnd['name']} wk{rnd['week']}: {e['winner'].owner.name} "
                    f"{e['winner_score']:.1f} def {e['loser'].owner.name} {e['loser_score']:.1f}")
                for team in (e["winner"], e["loser"]):
                    line = [
                        s for s in spots
                        if s.team_season_id == team.pk and s.week == rnd["week"]
                    ]
                    line.sort(key=lambda s: -s.points)
                    out(f"     {team.owner.name:<20} "
                        + ", ".join(f"{s.player_name} {s.points:.1f}" for s in line))
