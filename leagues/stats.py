"""Every computed number on the site.

Views and templates never do arithmetic -- they call in here. One place to fix a
definition ("does a tie count as half a win?") and one place to look when a
number on the page seems wrong.

Aggregates are built from `TeamSeason` and `Matchup` rows, which are already
keyed to merged people, so a manager who changed accounts is counted once.
"""

from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path as _Path

import numpy as _np

from django.db.models import Max, Q, Sum

from analytics import draft as _draft
from analytics import gameday as _gameday
from analytics import luck as _luck
from analytics import season_sim as _sim

from .models import DraftPick, League, Matchup, Owner, RosterSpot, Season, TeamSeason


# -- all-time records ---------------------------------------------------------


@dataclass
class OwnerRecord:
    owner: Owner
    seasons: int = 0
    first_year: int | None = None
    last_year: int | None = None
    wins: int = 0
    losses: int = 0
    ties: int = 0
    points_for: float = 0.0
    points_against: float = 0.0
    titles: int = 0
    runner_ups: int = 0
    top3: int = 0
    last_places: int = 0
    playoff_appearances: int = 0
    playoff_wins: int = 0
    playoff_losses: int = 0
    consolation_wins: int = 0
    consolation_losses: int = 0
    division_titles: int = 0
    regular_titles: int = 0
    points_titles: int = 0
    finishes: list[int] = field(default_factory=list)
    title_years: list[int] = field(default_factory=list)
    division_title_years: list[int] = field(default_factory=list)
    regular_title_years: list[int] = field(default_factory=list)
    points_title_years: list[int] = field(default_factory=list)
    playoff_years: list[int] = field(default_factory=list)
    best_finish: int | None = None

    @property
    def playoff_rate(self) -> float:
        return round(100 * self.playoff_appearances / self.seasons, 0) if self.seasons else 0.0

    @property
    def games(self) -> int:
        return self.wins + self.losses + self.ties

    @property
    def record(self) -> str:
        base = f"{self.wins}-{self.losses}"
        return f"{base}-{self.ties}" if self.ties else base

    @property
    def win_pct(self) -> float:
        return round(100 * (self.wins + 0.5 * self.ties) / self.games, 1) if self.games else 0.0

    @property
    def ppg(self) -> float:
        return round(self.points_for / self.games, 1) if self.games else 0.0

    @property
    def pa_per_g(self) -> float:
        return round(self.points_against / self.games, 1) if self.games else 0.0

    @property
    def avg_finish(self) -> float:
        return round(sum(self.finishes) / len(self.finishes), 1) if self.finishes else 0.0

    @property
    def playoff_record(self) -> str:
        """Championship bracket only."""
        return f"{self.playoff_wins}-{self.playoff_losses}"

    @property
    def consolation_record(self) -> str:
        return f"{self.consolation_wins}-{self.consolation_losses}"

    @property
    def has_consolation(self) -> bool:
        return bool(self.consolation_wins or self.consolation_losses)

    @property
    def span(self) -> str:
        if self.first_year is None:
            return "—"
        return f"{self.first_year}–{self.last_year}"


def all_time_records(league: League, active_only: bool = False) -> list[OwnerRecord]:
    """One row per person, across every completed season."""
    owners = league.owners.filter(is_manager=True)
    if active_only:
        owners = owners.filter(is_active=True)

    records = {o.pk: OwnerRecord(owner=o) for o in owners}

    team_seasons = (
        TeamSeason.objects.filter(season__league=league, season__is_complete=True)
        .select_related("season", "owner")
    )
    division_winners = _division_winners(league)
    regular_winners = _regular_season_winners(league)
    points_winners = _points_leaders(league)

    for ts in team_seasons:
        rec = records.get(ts.owner_id)
        if rec is None:
            continue
        year = ts.season.year
        rec.seasons += 1
        rec.first_year = year if rec.first_year is None else min(rec.first_year, year)
        rec.last_year = year if rec.last_year is None else max(rec.last_year, year)
        rec.wins += ts.wins
        rec.losses += ts.losses
        rec.ties += ts.ties
        rec.points_for += ts.points_for
        rec.points_against += ts.points_against

        if ts.final_standing:
            rec.finishes.append(ts.final_standing)
            rec.best_finish = (
                ts.final_standing
                if rec.best_finish is None
                else min(rec.best_finish, ts.final_standing)
            )
            if ts.final_standing == 1:
                rec.titles += 1
                rec.title_years.append(year)
            elif ts.final_standing == 2:
                rec.runner_ups += 1
            if ts.final_standing <= 3:
                rec.top3 += 1
            if ts.final_standing == ts.season.team_count:
                rec.last_places += 1
        if (year, ts.pk) in division_winners:
            rec.division_titles += 1
            rec.division_title_years.append(year)
        if (year, ts.pk) in regular_winners:
            rec.regular_titles += 1
            rec.regular_title_years.append(year)
        if (year, ts.pk) in points_winners:
            rec.points_titles += 1
            rec.points_title_years.append(year)
        # A playoff berth is making the bracket, which is a regular-season
        # placing -- not the same as having played a playoff game, and not the
        # same as simply having finished the season.
        if (
            ts.season.playoff_team_count
            and ts.regular_standing
            and ts.regular_standing <= ts.season.playoff_team_count
        ):
            rec.playoff_appearances += 1
            rec.playoff_years.append(year)

    # A playoff-flagged week contains both the championship bracket and the
    # consolation ladder. Only the bracket counts as a playoff record; the rest
    # is filed separately rather than inflating it.
    bracket_ids: set[int] = set()
    for season in league.seasons.filter(is_complete=True):
        for rnd in playoff_bracket(season):
            for entry in rnd["entries"]:
                if entry["type"] == "game":
                    bracket_ids.add(entry["id"])

    for m in Matchup.objects.filter(
        season__league=league, season__is_complete=True, is_playoff=True
    ).select_related("home", "away"):
        in_bracket = m.pk in bracket_ids
        for team, own, opp in (
            (m.home, m.home_score, m.away_score),
            (m.away, m.away_score, m.home_score),
        ):
            rec = records.get(team.owner_id)
            if rec is None or own == opp:
                continue
            if in_bracket:
                if own > opp:
                    rec.playoff_wins += 1
                else:
                    rec.playoff_losses += 1
            else:
                if own > opp:
                    rec.consolation_wins += 1
                else:
                    rec.consolation_losses += 1

    for rec in records.values():
        rec.title_years.sort()
        rec.division_title_years.sort()
        rec.regular_title_years.sort()
        rec.points_title_years.sort()
        rec.playoff_years.sort()

    return sorted(
        [r for r in records.values() if r.seasons],
        key=lambda r: (-r.titles, -r.win_pct, r.avg_finish),
    )


def _division_winners(league: League) -> set[tuple[int, int]]:
    """(year, teamseason_pk) for the winner of each division.

    Ranked by the platform's own regular-season standing, not by re-deriving it
    from record and points. Two teams tied at 7-6 are separated by the league's
    real tiebreakers -- head-to-head, division record -- which the platform has
    already applied and we don't have. Sorting by points-for instead gets those
    ties wrong: in one real season it handed a division to the team with more
    total points when the platform had seeded its rival three spots higher.
    """
    winners: set[tuple[int, int]] = set()
    for season in league.seasons.filter(is_complete=True).prefetch_related("team_seasons"):
        by_division: dict[str, list[TeamSeason]] = {}
        for ts in season.team_seasons.all():
            if ts.division_name:
                by_division.setdefault(ts.division_name, []).append(ts)
        if len(by_division) < 2:
            continue  # a single "division" is just the league
        for teams in by_division.values():
            best = sorted(
                teams,
                key=lambda t: (
                    t.regular_standing or 99,  # platform seed; 0 means unknown
                    -(t.wins + 0.5 * t.ties),
                    -t.points_for,
                ),
            )[0]
            winners.add((season.year, best.pk))
    return winners


def _regular_season_winners(league: League) -> set[tuple[int, int]]:
    """(year, teamseason_pk) for whoever finished first in the regular season.

    The platform's own seed decides it, for the same reason division titles use
    it: the real tiebreakers were applied there and aren't in our data.
    """
    winners: set[tuple[int, int]] = set()
    for season in league.seasons.filter(is_complete=True).prefetch_related("team_seasons"):
        teams = [t for t in season.team_seasons.all() if t.regular_standing]
        if not teams:
            continue
        best = min(teams, key=lambda t: t.regular_standing)
        if best.regular_standing == 1:
            winners.add((season.year, best.pk))
    return winners


def regular_season_points(season: Season) -> dict[int, float]:
    """Points scored per team in the regular season only.

    `TeamSeason.points_for` counts playoff and consolation games too, so it
    can't answer "who led the league in scoring" -- a team that played three
    extra weeks would win on volume.
    """
    totals: dict[int, float] = {}
    for m in Matchup.objects.filter(season=season, is_playoff=False):
        totals[m.home_id] = totals.get(m.home_id, 0.0) + m.home_score
        totals[m.away_id] = totals.get(m.away_id, 0.0) + m.away_score
    return totals


def _points_leaders(league: League) -> set[tuple[int, int]]:
    """(year, teamseason_pk) for the top regular-season scorer each season."""
    leaders: set[tuple[int, int]] = set()
    for season in league.seasons.filter(is_complete=True):
        totals = regular_season_points(season)
        if not totals:
            continue
        best = max(totals, key=lambda pk: totals[pk])
        leaders.add((season.year, best))
    return leaders


# -- head to head -------------------------------------------------------------


def head_to_head(league: League, active_only: bool = False) -> dict:
    """All-time W-L for every pair of managers, plus row totals."""
    qs = league.owners.filter(is_manager=True)
    if active_only:
        qs = qs.filter(is_active=True)
    owners = list(qs)
    index = {o.pk: o for o in owners}
    cells: dict[int, dict[int, dict]] = {
        a.pk: {b.pk: {"w": 0, "l": 0, "t": 0} for b in owners} for a in owners
    }

    for m in Matchup.objects.filter(season__league=league).select_related("home", "away"):
        a, b = m.home.owner_id, m.away.owner_id
        if a not in index or b not in index or a == b:
            continue
        if m.home_score > m.away_score:
            cells[a][b]["w"] += 1
            cells[b][a]["l"] += 1
        elif m.away_score > m.home_score:
            cells[a][b]["l"] += 1
            cells[b][a]["w"] += 1
        else:
            cells[a][b]["t"] += 1
            cells[b][a]["t"] += 1

    ordered = sorted(
        owners,
        key=lambda o: (not o.is_active, o.name.lower()),
    )
    rows = []
    for a in ordered:
        row_cells = []
        wins = losses = ties = 0
        for b in ordered:
            if a.pk == b.pk:
                row_cells.append({"self": True, "opponent": b})
                continue
            c = cells[a.pk][b.pk]
            played = c["w"] + c["l"] + c["t"]
            wins += c["w"]
            losses += c["l"]
            ties += c["t"]
            pct = round(100 * (c["w"] + 0.5 * c["t"]) / played, 0) if played else None
            row_cells.append(
                {
                    "self": False,
                    "opponent": b,
                    "w": c["w"],
                    "l": c["l"],
                    "t": c["t"],
                    "played": played,
                    "pct": pct,
                    "label": f"{c['w']}-{c['l']}" + (f"-{c['t']}" if c["t"] else ""),
                    **_shade(pct, played),
                }
            )
        total = wins + losses + ties
        rows.append(
            {
                "owner": a,
                "cells": row_cells,
                "wins": wins,
                "losses": losses,
                "ties": ties,
                "pct": round(100 * (wins + 0.5 * ties) / total, 1) if total else 0.0,
            }
        )
    return {"owners": ordered, "rows": rows}


def _seed_slots(size: int) -> list[int]:
    """Standard bracket seeding order: [1, 8, 4, 5, 2, 7, 3, 6] for eight slots.

    Built by repeatedly mirroring, which is what puts the top two seeds in
    opposite halves so they can only meet in the final.
    """
    order = [1]
    while len(order) < size:
        width = len(order) * 2
        order = [s for seed in order for s in (seed, width + 1 - seed)]
    return order


def _order_bracket(entries: list[dict], previous_order: dict[int, int]) -> list[dict]:
    """Lay a round out top-to-bottom the way a printed bracket reads.

    Round one is ordered by the seed-slot table, so a bye lands where its seed
    would sit rather than being stacked with the other byes. One house rule on
    top of that: when the 2 seed has a bye it goes at the *bottom* of the round,
    below every game, rather than in the middle where strict bracket geometry
    would put it. Later rounds inherit the previous round's ordering, so a
    winner stays in the same half of the page as the game it came from.
    """

    def anchor(entry: dict) -> int:
        if entry["type"] == "bye":
            return entry["seed"] or 99
        return min(entry["winner_seed"] or 99, entry["loser_seed"] or 99)

    if previous_order:
        def prior(entry: dict) -> int:
            pks = (
                (entry["winner"].pk, entry["loser"].pk)
                if entry["type"] == "game"
                else (entry["team"].pk,)
            )
            return min((previous_order.get(pk, 99) for pk in pks), default=99)

        return sorted(entries, key=lambda e: (prior(e), anchor(e)))

    size = 1
    while size < max(2, len(entries) * 2):
        size *= 2
    slots = _seed_slots(size)
    rank = {seed: i for i, seed in enumerate(slots)}

    def slot(entry: dict) -> int:
        if entry["type"] == "bye" and entry.get("seed") == 2:
            return len(slots) + 1  # the 2 seed's bye always sits last
        return rank.get(anchor(entry), 99)

    return sorted(entries, key=slot)


def _shade(pct: float | None, played: int) -> dict:
    """Diverging fill for a matrix cell: .500 is the neutral midpoint.

    Two hues plus a neutral middle, never a rainbow. Intensity is damped for
    small samples so one lucky 1-0 doesn't shout as loudly as a 9-2.
    """
    if pct is None or not played:
        return {"shade_var": "", "shade_pct": 0}
    distance = abs(pct - 50) / 50  # 0 at .500, 1 at a sweep
    confidence = min(played, 8) / 8
    return {
        "shade_var": "--diverge-high" if pct >= 50 else "--diverge-low",
        "shade_pct": round(10 + 42 * distance * confidence),
    }


def rivalry(league: League, a: Owner, b: Owner) -> dict:
    """Every meeting between two managers, most recent first."""
    meetings = (
        Matchup.objects.filter(season__league=league)
        .filter(
            Q(home__owner=a, away__owner=b) | Q(home__owner=b, away__owner=a)
        )
        .select_related("season", "home", "away", "home__owner", "away__owner")
        .order_by("-season__year", "-week")
    )
    games, a_w, b_w, ties = [], 0, 0, 0
    for m in meetings:
        a_side, b_side = (m.home, m.away) if m.home.owner_id == a.pk else (m.away, m.home)
        a_score = m.home_score if a_side is m.home else m.away_score
        b_score = m.away_score if a_side is m.home else m.home_score
        if a_score > b_score:
            a_w += 1
        elif b_score > a_score:
            b_w += 1
        else:
            ties += 1
        games.append(
            {
                "year": m.season.year,
                "week": m.week,
                "is_playoff": m.is_playoff,
                "a_team": a_side.team_name,
                "b_team": b_side.team_name,
                "a_score": a_score,
                "b_score": b_score,
                "margin": round(abs(a_score - b_score), 2),
            }
        )
    return {"a": a, "b": b, "a_wins": a_w, "b_wins": b_w, "ties": ties, "games": games}


# -- league-wide superlatives --------------------------------------------------


def game_records(league: League, season: Season | None = None, limit: int = 5) -> dict:
    """Extremes drawn from every matchup ever played."""
    qs = Matchup.objects.filter(season__league=league).select_related(
        "season", "home", "away", "home__owner", "away__owner"
    )
    if season:
        qs = qs.filter(season=season)

    sides = []
    for m in qs:
        sides.append(_side(m, m.home, m.home_score, m.away, m.away_score))
        sides.append(_side(m, m.away, m.away_score, m.home, m.home_score))
    if not sides:
        return {"high_scores": [], "low_scores": [], "blowouts": [], "nail_biters": [], "shootouts": []}

    games = [
        {
            "year": m.season.year,
            "week": m.week,
            "is_playoff": m.is_playoff,
            "id": m.pk,
            "winner": m.home if m.home_score >= m.away_score else m.away,
            "loser": m.away if m.home_score >= m.away_score else m.home,
            "win_score": max(m.home_score, m.away_score),
            "lose_score": min(m.home_score, m.away_score),
            "margin": m.margin,
            "total": m.total,
        }
        for m in qs
    ]

    out = {
        "high_scores": sorted(sides, key=lambda s: -s["score"])[:limit],
        "low_scores": sorted([s for s in sides if s["score"] > 0], key=lambda s: s["score"])[:limit],
        "blowouts": sorted(games, key=lambda g: -g["margin"])[:limit],
        "nail_biters": sorted([g for g in games if g["margin"] > 0], key=lambda g: g["margin"])[:limit],
        "shootouts": sorted(games, key=lambda g: -g["total"])[:limit],
    }
    for rows in out.values():
        attach_matchup_lineups(rows)
    return out


def _side(m: Matchup, team: TeamSeason, score: float, opp: TeamSeason, opp_score: float) -> dict:
    return {
        "id": m.pk,
        "year": m.season.year,
        "week": m.week,
        "is_playoff": m.is_playoff,
        "team": team,
        "owner": team.owner,
        "score": score,
        "opponent": opp,
        "opponent_score": opp_score,
        "won": score > opp_score,
    }


def attach_matchup_lineups(entries: list[dict]) -> None:
    """Hang both sides' starting lineups off record-book rows.

    Each row already names the two teams and the week; this fills in who they
    started. Rows whose week has no stored lineup keep `has_lineups` False and
    simply don't offer the eye icon.
    """
    wanted: set[tuple[int, int]] = set()
    for e in entries:
        pair = (
            (e["team"], e["opponent"]) if "team" in e else (e["winner"], e["loser"])
        )
        for team in pair:
            wanted.add((team.pk, e["week"]))
    if not wanted:
        return

    spots = RosterSpot.objects.filter(
        team_season_id__in={pk for pk, _ in wanted},
        week__in={wk for _, wk in wanted},
        is_starter=True,
    ).select_related("team_season")

    by_key: dict[tuple[int, int], list] = {}
    for spot in spots:
        by_key.setdefault((spot.team_season_id, spot.week), []).append(spot)

    for e in entries:
        if "team" in e:
            a, b = e["team"], e["opponent"]
            a_score, b_score = e["score"], e["opponent_score"]
        else:
            a, b = e["winner"], e["loser"]
            a_score, b_score = e["win_score"], e["lose_score"]
        a_line = by_key.get((a.pk, e["week"]), [])
        b_line = by_key.get((b.pk, e["week"]), [])
        # Both sides or nothing. A manager who never set a lineup in a
        # consolation game leaves one half of the dialog empty, which is worse
        # than not offering it.
        e["has_lineups"] = bool(a_line and b_line)
        e["sides"] = [
            (a, a_line, a_score, a_score >= b_score),
            (b, b_line, b_score, b_score > a_score),
        ]
        e["has_points"] = any(p.points for p in a_line + b_line)


def season_extremes(season: Season) -> dict:
    """Per-season superlatives used to prefill the awards table."""
    teams = list(season.team_seasons.select_related("owner"))
    if not teams:
        return {}
    records = game_records(season.league, season=season, limit=1)
    most_pf = max(teams, key=lambda t: t.points_for)
    fewest_pf = min(teams, key=lambda t: t.points_for)
    most_pa = max(teams, key=lambda t: t.points_against)
    unluckiest = max(teams, key=lambda t: (t.points_for - t.points_against, -t.wins))
    return {
        "most_points": most_pf,
        "fewest_points": fewest_pf,
        "most_points_against": most_pa,
        "unluckiest": unluckiest if unluckiest.final_standing > 3 else None,
        "high_game": (records.get("high_scores") or [None])[0],
        "low_game": (records.get("low_scores") or [None])[0],
        "blowout": (records.get("blowouts") or [None])[0],
        "nail_biter": (records.get("nail_biters") or [None])[0],
    }


# -- standings ----------------------------------------------------------------


def team_recaps_by_finish(season: Season) -> list:
    """Team recaps in final-standing order, so the champion's comes first."""
    finish = {t.owner_id: (t.final_standing or 99, t.regular_standing or 99)
              for t in season.team_seasons.all()}
    recaps = season.recaps.filter(owner__isnull=False).select_related("owner")
    return sorted(recaps, key=lambda r: finish.get(r.owner_id, (99, 99)))


def season_standings(season: Season) -> list[TeamSeason]:
    # co_owners is prefetched because a team can be run by two people and the
    # standings row names both.
    teams = list(season.team_seasons.select_related("owner").prefetch_related("co_owners"))
    if season.is_complete and any(t.final_standing for t in teams):
        return sorted(teams, key=lambda t: t.final_standing or 99)
    if not any(t.wins or t.losses or t.ties for t in teams):
        # Nobody has played. There is no standing to show, so list the field by
        # manager rather than implying an order the season hasn't earned.
        return sorted(teams, key=lambda t: t.owner.name.lower())
    return sorted(teams, key=lambda t: (-(t.wins + 0.5 * t.ties), -t.points_for, t.team_name))


def playoff_bracket(season: Season) -> list[dict]:
    """The championship bracket, round by round.

    Playoff weeks also contain consolation games, so the bracket is walked
    forward from the seeded field instead of taking every game in those weeks:
    start with the teams that made the playoffs, and each round keep only games
    where *both* sides are still alive. Teams that are alive but not playing
    have a bye, which is how the 6-team format's top two seeds are handled.
    """
    if not season.reg_season_weeks or not season.playoff_team_count:
        return []

    seeded = [
        t
        for t in season.team_seasons.select_related("owner")
        if t.regular_standing and t.regular_standing <= season.playoff_team_count
    ]
    if len(seeded) < 2:
        return []

    matchups = list(
        season.matchups.filter(is_playoff=True).select_related(
            "home", "away", "home__owner", "away__owner"
        )
    )
    if not matchups:
        return []

    seeds = {t.pk: t.regular_standing for t in seeded}
    alive = {t.pk: t for t in seeded}
    weeks = sorted({m.week for m in matchups})
    rounds: list[dict] = []
    previous_order: dict[int, int] = {}

    for week in weeks:
        if len(alive) <= 1:
            break
        games, winners = [], {}
        for m in matchups:
            if m.week != week or m.home_id not in alive or m.away_id not in alive:
                continue
            hi, lo = (m.home, m.away) if m.home_score >= m.away_score else (m.away, m.home)
            hi_score = max(m.home_score, m.away_score)
            lo_score = min(m.home_score, m.away_score)
            games.append(
                {
                    "id": m.pk,
                    "week": m.week,
                    "winner": hi,
                    "loser": lo,
                    "winner_seed": seeds.get(hi.pk),
                    "loser_seed": seeds.get(lo.pk),
                    "winner_score": hi_score,
                    "loser_score": lo_score,
                    "margin": round(hi_score - lo_score, 2),
                    # Populated below where lineups exist for that week.
                    "winner_lineup": [],
                    "loser_lineup": [],
                    "has_lineups": False,
                }
            )
            winners[hi.pk] = hi

        if not games:
            continue

        played = {t.pk for g in games for t in (g["winner"], g["loser"])}
        byes = [t for pk, t in alive.items() if pk not in played]

        entries = [{"type": "game", **g} for g in games] + [
            {"type": "bye", "team": t, "seed": seeds.get(t.pk)} for t in byes
        ]
        entries = _order_bracket(entries, previous_order)

        rounds.append({"week": week, "entries": entries})
        previous_order = {
            pk: index
            for index, e in enumerate(entries)
            for pk in (
                (e["winner"].pk, e["loser"].pk) if e["type"] == "game" else (e["team"].pk,)
            )
        }
        alive = {**winners, **{t.pk: t for t in byes}}

    for index, rnd in enumerate(rounds):
        remaining = len(rounds) - index
        rnd["name"] = {1: "Championship", 2: "Semifinals", 3: "Quarterfinals"}.get(
            remaining, f"Round {index + 1}"
        )

    _attach_lineups(season, rounds)
    return rounds


def _attach_lineups(season: Season, rounds: list[dict]) -> None:
    """Hang each side's starting lineup off its bracket game.

    Fetched in one query for the whole bracket rather than per game, and only
    starters -- the bench isn't part of what decided the matchup.
    """
    wanted = {
        (e["winner"].pk, e["week"]) for r in rounds for e in r["entries"] if e["type"] == "game"
    } | {
        (e["loser"].pk, e["week"]) for r in rounds for e in r["entries"] if e["type"] == "game"
    }
    if not wanted:
        return

    spots = RosterSpot.objects.filter(
        team_season__season=season,
        week__in={week for _, week in wanted},
        is_starter=True,
    ).select_related("team_season")

    by_key: dict[tuple[int, int], list] = {}
    for spot in spots:
        by_key.setdefault((spot.team_season_id, spot.week), []).append(spot)

    for rnd in rounds:
        for entry in rnd["entries"]:
            if entry["type"] != "game":
                continue
            entry["winner_lineup"] = by_key.get((entry["winner"].pk, entry["week"]), [])
            entry["loser_lineup"] = by_key.get((entry["loser"].pk, entry["week"]), [])
            # Both sides or nothing — see attach_matchup_lineups.
            entry["has_lineups"] = bool(entry["winner_lineup"] and entry["loser_lineup"])
            entry["sides"] = [
                (entry["winner"], entry["winner_lineup"], entry["winner_score"], True),
                (entry["loser"], entry["loser_lineup"], entry["loser_score"], False),
            ]


def divisions(season: Season) -> list[dict]:
    """Teams grouped by division, each ordered by record."""
    grouped: dict[str, list[TeamSeason]] = {}
    for ts in season.team_seasons.select_related("owner"):
        grouped.setdefault(ts.division_name or "League", []).append(ts)
    order = list(season.divisions.values()) if season.divisions else sorted(grouped)
    out = []
    for name in order:
        teams = grouped.get(name)
        if not teams:
            continue
        out.append(
            {
                "name": name,
                "teams": sorted(
                    teams, key=lambda t: (-(t.wins + 0.5 * t.ties), -t.points_for, t.team_name)
                ),
            }
        )
    for name, teams in grouped.items():
        if not any(d["name"] == name for d in out):
            out.append({"name": name, "teams": teams})
    return out


# -- per-manager --------------------------------------------------------------


def owner_profile(league: League, owner: Owner) -> dict:
    record = next(
        (r for r in all_time_records(league) if r.owner.pk == owner.pk), OwnerRecord(owner=owner)
    )
    seasons = list(
        owner.team_seasons.select_related("season").order_by("-season__year")
    )
    best_game = (
        Matchup.objects.filter(season__league=league)
        .filter(Q(home__owner=owner) | Q(away__owner=owner))
        .select_related("season", "home", "away")
    )
    top = None
    for m in best_game:
        score = m.home_score if m.home.owner_id == owner.pk else m.away_score
        if top is None or score > top["score"]:
            top = {"score": score, "year": m.season.year, "week": m.week}
    return {"record": record, "seasons": seasons, "top_game": top}


@lru_cache(maxsize=8)
def league_totals(league_pk: int) -> dict:
    league = League.objects.get(pk=league_pk)
    completed = league.seasons.filter(is_complete=True)
    return {
        "seasons": completed.count(),
        "managers": league.owners.filter(is_manager=True).count(),
        "matchups": Matchup.objects.filter(season__league=league).count(),
        "points": round(
            sum(t.points_for for t in TeamSeason.objects.filter(season__league=league)), 1
        ),
    }


def final_roster_week(season: Season) -> int | None:
    """The last week whose lineups were captured, if any were.

    Rosters are stored for every week now, so this has to ask for the highest
    one — `.first()` follows RosterSpot's own ordering and hands back week 1,
    which would show the season's opening lineup under "final standings".
    """
    return RosterSpot.objects.filter(team_season__season=season).aggregate(
        last=Max("week")
    )["last"]


def final_roster_has_points(season: Season) -> bool:
    """ESPN serves 2013-2017 lineups without per-player scoring, so the points
    column is hidden for those years rather than shown as a wall of zeros."""
    return RosterSpot.objects.filter(team_season__season=season, points__gt=0).exists()


def attach_final_lineups(season: Season, teams: list[TeamSeason]) -> int | None:
    """Hang the opening and championship-week lineups on each team.

    `team.roster_spots` spans every week, so rendering it whole repeats each
    player once per week. The standings expander wants two: where a roster
    started and where it ended up.

    The last week is derived per season rather than hardcoded -- the NFL added
    a regular-season game in 2021, which moved this league's championship from
    week 16 to week 17. Assuming either number is wrong for half the archive.
    """
    week = final_roster_week(season)
    if week is None:
        for team in teams:
            team.final_lineup = []
            team.first_lineup = []
            team.compare_rows = []
        return None

    weeks = sorted(
        RosterSpot.objects.filter(team_season__season=season)
        .values_list("week", flat=True)
        .distinct()
    )
    opening = weeks[0] if weeks else None
    season.opening_week = opening
    season.title_week = week

    by_team: dict[int, list] = {}
    first_by_team: dict[int, list] = {}
    for spot in RosterSpot.objects.filter(
        team_season__season=season, week__in={week, opening}
    ):
        target = by_team if spot.week == week else first_by_team
        target.setdefault(spot.team_season_id, []).append(spot)

    for team in teams:
        team.final_lineup = by_team.get(team.pk, [])
        team.first_lineup = first_by_team.get(team.pk, []) if opening != week else []
        team.compare_rows = _compare_lineups(team.first_lineup, team.final_lineup)
    return week


def _compare_lineups(first: list, last: list) -> list[dict]:
    """Slot-by-slot diff between two weeks of the same roster.

    Starters only, paired by lineup slot in reading order. A slot can hold the
    same player in both weeks (`kept`), different players (`changed`), or exist
    in only one of them, which happens when a league changes its lineup rules
    mid-archive.
    """
    def starters(rows):
        out: dict[str, list] = {}
        for r in rows:
            if r.is_starter:
                out.setdefault(r.slot, []).append(r)
        return out

    a, b = starters(first), starters(last)
    rows = []
    for slot in sorted(set(a) | set(b), key=lambda s: (slot_rank_for(s), s)):
        left, right = a.get(slot, []), b.get(slot, [])
        for i in range(max(len(left), len(right))):
            one = left[i] if i < len(left) else None
            two = right[i] if i < len(right) else None
            rows.append(
                {
                    "slot": slot,
                    "first": one,
                    "last": two,
                    "kept": bool(one and two and one.player_name == two.player_name),
                }
            )
    return rows


def slot_rank_for(slot: str) -> int:
    from .ingest.base import slot_rank

    return slot_rank(slot)


def final_roster_has_projections(season: Season) -> bool:
    """Projections are rarer than points and tracked separately.

    Sleeper has no per-week projection that matches a league's own scoring --
    its public feed carries generic PPR numbers for a minority of players -- so
    a Sleeper season shows actual points with no Proj or +/- column, rather than
    a difference computed against the wrong baseline.
    """
    return RosterSpot.objects.filter(team_season__season=season, projected__gt=0).exists()


# Position colours reuse the validated categorical slots rather than inventing
# new hues, so the board stays inside the palette the rest of the site uses.
POSITION_VAR = {
    "QB": "--cat-1", "RB": "--cat-3", "WR": "--cat-2", "TE": "--cat-4",
    "K": "--text-faint", "D/ST": "--text-faint", "DEF": "--text-faint",
}


def draft_board(season: Season) -> dict:
    """The draft laid out as a grid: one column per draft slot, one row per round.

    Two shapes come out of this. In a redraft league every team holds exactly
    one pick per round, so a column *is* a manager and the header says so. In a
    dynasty rookie draft picks get traded -- one manager can go into a rookie
    draft holding three of the fourteen first-rounders -- so a
    column is just a slot, several of which can belong to one person. Keying
    the grid by team in that case silently drops picks and duplicates players,
    so the board is keyed by slot and only *claims* to be per-manager when the
    data supports it.

    Snake rounds are served in pick order and flipped here, so a column holds
    the same slot position down the page while the round still reads left to
    right in the order the picks were made.
    """
    picks = list(
        DraftPick.objects.filter(season=season).select_related("team_season__owner")
    )
    if not picks:
        return {}

    by_round: dict[int, list[DraftPick]] = {}
    for pick in picks:
        by_round.setdefault(pick.round_num, []).append(pick)
    for rows in by_round.values():
        rows.sort(key=lambda p: p.slot)

    width = max(len(rows) for rows in by_round.values())

    # Per-manager columns only hold when every round gives every team exactly
    # one pick, and every round is the same width.
    team_aligned = True
    first_teams = [p.team_season_id for p in by_round[min(by_round)]]
    for rows in by_round.values():
        ids = [p.team_season_id for p in rows]
        if len(rows) != width or len(set(ids)) != len(ids) or set(ids) != set(first_teams):
            team_aligned = False
            break

    columns = [p.team_season for p in by_round[min(by_round)]] if team_aligned else []

    rounds = []
    for number in sorted(by_round):
        row = by_round[number]
        snake = season.draft_type == "snake" and number % 2 == 0
        cells = list(reversed(row)) if snake else list(row)
        if team_aligned:
            by_team = {c.team_season_id: c for c in cells}
            cells = [by_team.get(t.pk) for t in columns]
        else:
            cells = cells + [None] * (width - len(cells))
        rounds.append({"number": number, "reversed": snake, "cells": cells})

    return {
        "columns": columns,
        "team_aligned": team_aligned,
        "rounds": rounds,
        "width": width,
        "slot_numbers": list(range(1, width + 1)),
        "type": season.draft_type or "",
        "total": len(picks),
        "is_rookie_draft": bool(season.draft_rounds and season.draft_rounds <= 6),
        "legend": _draft_legend({p.position for p in picks if p.position}),
    }


def _draft_legend(positions: set[str]) -> list[dict]:
    """Legend entries, one per *colour* rather than one per position.

    The palette has four validated categorical slots, which go to the four
    skill positions. Kickers, defences and IDP slots all share the muted grey,
    so listing them separately would put four identical swatches in the legend
    and imply a distinction the board doesn't draw.
    """
    out = [
        {"label": p, "var": POSITION_VAR[p]}
        for p in ("QB", "RB", "WR", "TE")
        if p in positions
    ]
    rest = sorted(positions - {"QB", "RB", "WR", "TE"})
    if rest:
        out.append({"label": " · ".join(rest), "var": "--text-faint"})
    return out


def position_var(position: str) -> str:
    return POSITION_VAR.get((position or "").upper(), "--text-dim")


def rivalry_week(league: League, cfg: dict) -> dict:
    """The league's named rivalries, with the all-time record behind each.

    These are declared in the league config rather than derived from a
    schedule: a rivalry is a thing the league agreed on, and the fixture that
    expresses it moves around. One league's pairs happen to be a single
    week's slate; another's were named by the commissioner for a week that
    hasn't been played yet. Both are just pairs of people here.

    Every pair is resolved against real owners and anything that doesn't match
    is reported rather than silently dropped -- a typo in a name would
    otherwise quietly delete a rivalry from the page.
    """
    block = cfg.get("rivalry") or {}
    pairs = [p for p in (block.get("pairs") or []) if len(p) == 2]
    if not pairs:
        return {}

    by_name = {o.name: o for o in league.owners.all()}
    rows, unmatched = [], []
    for left, right in pairs:
        a, b = by_name.get(left), by_name.get(right)
        if a is None or b is None:
            unmatched.append(next(n for n, o in ((left, a), (right, b)) if o is None))
            continue
        record = rivalry(league, a, b)
        games = record.get("games") or []
        rows.append(
            {
                "a": a,
                "b": b,
                "record": record,
                # `rivalry()` returns the games, not a count; the card wants the
                # count and "never met" hinges on it being right.
                "meetings": len(games),
                "last": games[0] if games else None,
            }
        )

    return {
        "week": block.get("week"),
        "from_season": block.get("from_season"),
        "pairs": rows,
        "unmatched": unmatched,
    }


def rival_of(league: League, owner: Owner, cfg: dict) -> dict | None:
    """One manager's designated rival, seen from that manager's side.

    `rivalry()` reports wins in the order the pair was configured, so rendering
    it raw puts the same "3-0" on both managers' pages -- one of whom is 0-3.
    `mine` and `theirs` are always oriented to whoever's page this is.
    """
    board = rivalry_week(league, cfg)
    for row in board.get("pairs", []):
        if owner.pk not in (row["a"].pk, row["b"].pk):
            continue
        record = row["record"]
        is_a = row["a"].pk == owner.pk
        return {
            "other": row["b"] if is_a else row["a"],
            "record": record,
            "meetings": row["meetings"],
            "mine": record["a_wins"] if is_a else record["b_wins"],
            "theirs": record["b_wins"] if is_a else record["a_wins"],
            "ties": record.get("ties", 0),
        }
    return None


# --------------------------------------------------------------------- models
# The models live in `analytics/` (plain Python + NumPy, no Django). These
# adapters turn database rows into their inputs and their outputs into rows a
# template can print. Results are cached per process: the data only changes when
# `seed_from_json` runs, which is a separate process.

SIMS = 10_000
BACKTEST_JSON = _Path(__file__).resolve().parent.parent / "analytics" / "projections" / "results" / "backtest_2024_2025.json"


def _sim_input(season: Season) -> tuple[list[TeamSeason], _sim.SeasonInput]:
    teams = list(season.team_seasons.select_related("owner").order_by("pk"))
    index = {t.pk: i for i, t in enumerate(teams)}
    games = [
        _sim.Game(m.week, index[m.home_id], index[m.away_id], m.home_score, m.away_score)
        for m in season.matchups.filter(is_playoff=False, week__lte=season.reg_season_weeks)
        if m.home_id in index and m.away_id in index
    ]
    names = sorted({t.division_name for t in teams if t.division_name})
    divisions = [names.index(t.division_name) for t in teams] if len(names) >= 2 and all(t.division_name for t in teams) else []
    # Whether division winners were seeded first is a league setting the data
    # doesn't carry, so read it off the final table: it held if every division
    # winner finished inside the top len(divisions) seeds.
    first = False
    if divisions:
        best: dict[str, TeamSeason] = {}
        for t in teams:
            cur = best.get(t.division_name)
            if cur is None or (t.regular_standing or 99) < (cur.regular_standing or 99):
                best[t.division_name] = t
        first = all((t.regular_standing or 99) <= len(names) for t in best.values())
    return teams, _sim.SeasonInput(
        teams=[str(t.pk) for t in teams],
        games=games,
        reg_weeks=season.reg_season_weeks,
        playoff_teams=season.playoff_team_count,
        divisions=divisions,
        division_winners_first=first,
    )


@lru_cache(maxsize=None)
def _complete_inputs(league_pk: int) -> dict[int, tuple[list[TeamSeason], _sim.SeasonInput]]:
    seasons = Season.objects.filter(league_id=league_pk, is_complete=True).exclude(reg_season_weeks=0)
    out = {}
    for s in seasons.order_by("year"):
        teams, si = _sim_input(s)
        if si.games and si.playoff_teams:
            out[s.year] = (teams, si)
    return out


def _priors_without(league_pk: int, year: int) -> _sim.Priors:
    """Scoring spreads learned from every *other* season, so a season's odds never peek at it."""
    others = [si for y, (_, si) in _complete_inputs(league_pk).items() if y != year]
    return _sim.fit_priors(others)


def _actual_seeds(teams: list[TeamSeason], playoff_teams: int) -> list[int] | None:
    seeded = sorted((t.regular_standing, i) for i, t in enumerate(teams) if t.regular_standing)
    if len(seeded) < playoff_teams:
        return None
    return [i for _, i in seeded[:playoff_teams]]


@lru_cache(maxsize=None)
def _odds_by_week(league_pk: int, year: int) -> list[_sim.Odds] | None:
    inputs = _complete_inputs(league_pk)
    if year not in inputs:
        return None
    teams, si = inputs[year]
    priors = _priors_without(league_pk, year)
    odds = [
        _sim.simulate(_sim.through_week(si, w), priors, SIMS, seed=7 + w)
        for w in range(si.reg_weeks)
    ]
    # After the last regular-season week the field is known: use the real seeds.
    odds.append(_sim.simulate(si, priors, SIMS, seed=7 + si.reg_weeks,
                              seeds=_actual_seeds(teams, si.playoff_teams)))
    return odds


def _heat(pct: float) -> dict:
    """Sequential fill for an odds cell: one hue, stronger with probability."""
    return {"shade_var": "--diverge-high", "shade_pct": round(5 + 67 * pct)}


def season_odds(season: Season) -> dict | None:
    """Playoff odds after every week, title odds entering the bracket, and the big swings."""
    odds = _odds_by_week(season.league_id, season.year)
    if not odds:
        return None
    teams, si = _complete_inputs(season.league_id)[season.year]
    weeks = list(range(si.reg_weeks + 1))
    rows = []
    for i, t in enumerate(teams):
        cells = []
        for w in weeks:
            pct = float(odds[w].playoff[i])
            cells.append({"week": w, "pct": round(100 * pct), **_heat(pct)})
        rows.append({
            "team": t,
            "owner": t.owner,
            "cells": cells,
            "preseason_title": round(100 * float(odds[0].title[i]), 1),
            "title": round(100 * float(odds[-1].title[i]), 1),
            "made": bool(t.regular_standing and t.regular_standing <= si.playoff_teams),
            "champion": t.final_standing == 1,
        })
    rows.sort(key=lambda r: (r["team"].regular_standing or 99, -r["team"].points_for))

    # Biggest single-week moves in playoff odds, with the game that caused them.
    games = {}
    for m in season.matchups.filter(is_playoff=False).select_related("home__owner", "away__owner"):
        games[(m.week, m.home_id)] = (m, m.home_score, m.away_score, m.away)
        games[(m.week, m.away_id)] = (m, m.away_score, m.home_score, m.home)
    swings = []
    for i, t in enumerate(teams):
        for w in range(1, si.reg_weeks + 1):
            before, after = float(odds[w - 1].playoff[i]), float(odds[w].playoff[i])
            game = games.get((w, t.pk))
            if game:
                swings.append({
                    "owner": t.owner, "week": w, "before": round(100 * before), "after": round(100 * after),
                    "delta": round(100 * (after - before)), "score": game[1], "opp_score": game[2],
                    "opponent": game[3].owner, "won": game[1] > game[2],
                })
    swings.sort(key=lambda s: -abs(s["delta"]))
    return {"weeks": weeks, "rows": rows, "swings": swings[:4], "sims": SIMS, "sims_label": f"{SIMS:,}",
            "playoff_teams": si.playoff_teams, "byes": _sim.byes_for(si.playoff_teams),
            "division_rule": si.division_winners_first}


@lru_cache(maxsize=None)
def _luck_rows(league_pk: int, year: int) -> list[_luck.TeamLuck]:
    inputs = _complete_inputs(league_pk)
    if year not in inputs:
        return []
    teams, si = inputs[year]
    by_week: dict[int, list] = {}
    for g in si.games:
        if g.home_score is not None:
            by_week.setdefault(g.week, []).append((str(teams[g.home].pk), str(teams[g.away].pk), g.home_score, g.away_score))
    return _luck.season_luck([by_week[w] for w in sorted(by_week)])


def season_luck(season: Season) -> list[dict]:
    teams = {str(t.pk): t for t in season.team_seasons.select_related("owner")}
    rows = []
    for r in _luck_rows(season.league_id, season.year):
        t = teams[r.team]
        rows.append({
            "team": t, "owner": t.owner, "wins": r.wins, "expected": r.expected_wins, "luck": r.luck,
            "schedule_min": r.schedule_min, "schedule_max": r.schedule_max,
            "schedule_rank": r.schedule_rank, "schedules": len(r.schedule_wins),
        })
    rows.sort(key=lambda r: -r["luck"])
    return rows


@lru_cache(maxsize=None)
def model_calibration(league_pk: int) -> dict | None:
    """How good were the playoff odds? Scored against what actually happened, every season."""
    inputs = _complete_inputs(league_pk)
    preds = []  # (fraction of season played, week, predicted, made, base rate)
    champs = []
    for year, (teams, si) in inputs.items():
        odds = _odds_by_week(league_pk, year)
        base = si.playoff_teams / len(teams)
        for w, o in enumerate(odds[:-1]):  # the final column uses the real seeds
            for i, t in enumerate(teams):
                made = 1.0 if t.regular_standing and t.regular_standing <= si.playoff_teams else 0.0
                preds.append((w / si.reg_weeks, w, float(o.playoff[i]), made, base))
        for i, t in enumerate(teams):
            if t.final_standing == 1:
                champs.append((float(odds[-1].title[i]), 1 / si.playoff_teams))
    if not preds:
        return None
    P = _np.array(preds)
    stages = []
    for label, lo, hi in (("Before week 1", -0.01, 0.01), ("First quarter", 0.01, 0.30),
                          ("Midseason", 0.30, 0.60), ("Stretch run", 0.60, 0.99)):
        sel = P[(P[:, 0] > lo) & (P[:, 0] <= hi)]
        brier = float(_np.mean((sel[:, 2] - sel[:, 3]) ** 2))
        base = float(_np.mean((sel[:, 4] - sel[:, 3]) ** 2))
        stages.append({"label": label, "n": len(sel), "brier": round(brier, 3), "base": round(base, 3),
                       "skill": round(100 * (1 - brier / base)) if base else 0})
    mid = P[P[:, 1] >= 1]
    bins = []
    for lo, hi in ((0, .1), (.1, .3), (.3, .5), (.5, .7), (.7, .9), (.9, 1.0001)):
        sel = mid[(mid[:, 2] >= lo) & (mid[:, 2] < hi)]
        if len(sel):
            bins.append({"label": f"{round(100 * lo)}–{min(100, round(100 * hi))}%", "n": len(sel),
                         "predicted": round(100 * float(sel[:, 2].mean())),
                         "actual": round(100 * float(sel[:, 3].mean()))})
    C = _np.array(champs) if champs else _np.zeros((0, 2))
    return {
        "seasons": len(inputs),
        "team_seasons": sum(len(t) for t, _ in inputs.values()),
        "stages": stages,
        "bins": bins,
        "champ_title_pct": round(100 * float(C[:, 0].mean()), 1) if len(C) else None,
        "champ_base_pct": round(100 * float(C[:, 1].mean()), 1) if len(C) else None,
        "priors": _sim.fit_priors([si for _, si in inputs.values()]),
        "sims": SIMS,
        "sims_label": f"{SIMS:,}",
    }


def luck_leaderboard(league: League) -> dict:
    """Career luck (actual minus all-play expected wins), plus the extreme single seasons."""
    career: dict[int, dict] = {}
    seasons_rows = []
    for year in _complete_inputs(league.pk):
        season = league.seasons.get(year=year)
        for r in season_luck(season):
            if not r["owner"].is_manager:
                continue
            c = career.setdefault(r["owner"].pk, {"owner": r["owner"], "luck": 0.0, "seasons": 0, "wins": 0.0, "expected": 0.0})
            c["luck"] += r["luck"]
            c["wins"] += r["wins"]
            c["expected"] += r["expected"]
            c["seasons"] += 1
            seasons_rows.append({**r, "year": year})
    rows = sorted(career.values(), key=lambda c: -c["luck"])
    for c in rows:
        c["luck"] = round(c["luck"], 1)
        c["expected"] = round(c["expected"], 1)
        c["per_season"] = round(c["luck"] / c["seasons"], 2) if c["seasons"] else 0
    seasons_rows.sort(key=lambda r: -r["luck"])
    return {"career": rows, "luckiest": seasons_rows[:3], "unluckiest": seasons_rows[::-1][:3]}


def draft_tendencies(league: League, seasons: int = 5) -> dict | None:
    """Each current manager's habits over their last few snake drafts.

    The round a manager first takes each position is comparable across draft
    seats in a way the overall pick number is not, so that is the unit here --
    the same profile `manage.py manager_intel` maps onto a live draft order.
    """
    drafts = list(
        league.seasons.filter(draft_type="snake", draft_rounds__gte=10)
        .order_by("-year")[:seasons]
    )
    if len(drafts) < 2:
        return None
    first: dict[int, dict[str, list[int]]] = {}
    early: dict[int, dict[str, int]] = {}
    owners: dict[int, Owner] = {}
    years = sorted(s.year for s in drafts)
    for pick in DraftPick.objects.filter(season__in=drafts).select_related("team_season__owner").order_by("overall"):
        owner = pick.team_season.owner
        if not owner.is_active or not pick.position:
            continue
        owners[owner.pk] = owner
        rec = first.setdefault(owner.pk, {})
        key = (pick.season_id, pick.position)
        seen = rec.setdefault("_seen", [])
        if key not in seen:
            seen.append(key)
            rec.setdefault(pick.position, []).append(pick.round_num)
        if pick.round_num <= 3:
            e = early.setdefault(owner.pk, {})
            e[pick.position] = e.get(pick.position, 0) + 1
    rows = []
    for pk, owner in owners.items():
        rec = first[pk]
        med = {}
        for pos in ("QB", "RB", "WR", "TE"):
            rounds = sorted(rec.get(pos, []))
            med[pos] = rounds[len(rounds) // 2] if rounds else None
        e = early.get(pk, {})
        total = sum(e.values()) or 1
        rows.append({"owner": owner, "first": med, "drafts": len({s for s, _ in rec["_seen"]}),
                     "early_rb": round(100 * e.get("RB", 0) / total)})
    rows.sort(key=lambda r: (r["first"]["QB"] or 99))
    return {"rows": rows, "years": years}


def _weekly_rosters_real(season: Season) -> bool:
    """True when a season's lineups really change from week to week.

    ESPN's pre-2019 endpoint serves only each team's end-of-season roster,
    which the ingest copies into every week. A player cut in October is simply
    absent from those years, so they can't say what a draft pick returned.
    """
    weeks: dict[int, dict[int, set]] = {}
    for team_id, week, name in RosterSpot.objects.filter(team_season__season=season).values_list(
        "team_season_id", "week", "player_name"
    ):
        weeks.setdefault(team_id, {}).setdefault(week, set()).add(name)
    return any(len({frozenset(v) for v in by_week.values()}) > 1 for by_week in weeks.values())


def _pick_label(p: "_draft.Pick", finish: bool) -> str:
    if finish:
        return f"{p.position}{p.finish}" if p.finish is not None else "never rostered"
    return f"{p.position}{p.taken}"


@lru_cache(maxsize=None)
def draft_review(league_pk: int) -> dict:
    """Every full draft graded by what happened after.

    Two samples. Draft *order* is reliable in every season, so the draft-slot
    question uses all of them. Draft *value* needs each player's season points,
    which only exist where weekly rosters are real (see `_weekly_rosters_real`).
    Points are regular-season points scored while on any roster in the league,
    whoever held him.
    """
    league = League.objects.get(pk=league_pk)
    full = list(
        league.seasons.filter(is_complete=True, draft_type="snake", draft_rounds__gte=10).order_by("year")
    )

    # -- does draft position matter? ------------------------------------------
    slot_rows, slot_years = [], []
    for season in full:
        first = list(season.draft_picks.filter(round_num=1).select_related("team_season"))
        # A traded first-rounder means slot is no longer the team's draft position.
        if len(first) != season.team_count or len({p.team_season_id for p in first}) != len(first):
            continue
        slot_years.append(season.year)
        for p in first:
            t = p.team_season
            games = t.wins + t.losses + t.ties
            if games:
                made = bool(t.regular_standing and t.regular_standing <= season.playoff_team_count)
                slot_rows.append((p.slot, (t.wins + 0.5 * t.ties) / games, made, t.final_standing == 1))
    slots = _draft.slot_summary(slot_rows) if len(slot_years) >= 3 else None
    if slots:
        r = slots["r"]
        slots["verdict"] = (
            "Draft position barely matters here" if abs(r) < 0.1
            else "Earlier picks win more often" if r < 0 else "Later picks win more often"
        )

    # -- what did each pick return? -------------------------------------------
    picks: list[_draft.Pick] = []
    team_rows, value_years, skipped_years = [], [], []
    for season in full:
        if not _weekly_rosters_real(season):
            skipped_years.append(season.year)
            continue
        season_points: dict[str, tuple[str, float]] = {}
        for name, pos, pts in (
            RosterSpot.objects.filter(team_season__season=season, week__lte=season.reg_season_weeks)
            .values("player_name", "position").annotate(total=Sum("points"))
            .values_list("player_name", "position", "total")
        ):
            known_pos, known_pts = season_points.get(name, (pos, 0.0))
            season_points[name] = (known_pos or pos, known_pts + (pts or 0))
        if not any(pts for _, pts in season_points.values()):
            skipped_years.append(season.year)
            continue
        finish = _draft.positional_finish(season_points)
        drafted: dict[TeamSeason, float] = {}
        for p in season.draft_picks.select_related("team_season__owner"):
            pos, pts = season_points.get(p.player_name, (p.position, 0.0))
            picks.append(_draft.Pick(
                year=season.year, team=p.team_season, round=p.round_num, overall=p.overall,
                player=p.player_name, position=pos or p.position, points=pts,
                finish=finish.get(p.player_name), team_count=season.team_count,
            ))
            drafted[p.team_season] = drafted.get(p.team_season, 0.0) + pts
        for t, pts in drafted.items():
            made = bool(t.regular_standing and t.regular_standing <= season.playoff_team_count)
            team_rows.append((season.year, t, pts, t.regular_standing, made, t.final_standing == 1))
        value_years.append(season.year)
    _draft.tag_draft_order(picks)

    def card(p: _draft.Pick) -> dict:
        return {"year": p.year, "round": p.round, "player": p.player, "owner": p.team.owner,
                "taken": _pick_label(p, finish=False), "finish": _pick_label(p, finish=True),
                "points": round(p.points)}

    outcome = _draft.draft_vs_finish(team_rows)
    managers = []
    if outcome:
        by_owner: dict[int, list] = {}
        for rank, _standing, team in outcome["ranks"]:
            by_owner.setdefault(team.owner_id, []).append((rank, team))
        for ranks in by_owner.values():
            if len(ranks) >= 3:
                best_rank, best_team = min(ranks, key=lambda r: (r[0], -r[1].season.year))
                managers.append({"owner": ranks[0][1].owner, "drafts": len(ranks),
                                 "avg_rank": round(sum(r for r, _ in ranks) / len(ranks), 1),
                                 "best_year": best_team.season.year, "best_rank": best_rank})
        managers.sort(key=lambda m: m["avg_rank"])
        for b in outcome["best"]:
            b["owner"] = b["team"].owner
    rounds = _draft.round_summary(picks) if picks else []
    rookie_drafts = league.seasons.filter(draft_rounds__gt=0, draft_rounds__lt=10).exists()
    return {
        "slots": slots,
        "slot_years": slot_years,
        "rounds": rounds,
        "round1_hit": rounds[0]["hit_pct"] if rounds else None,
        "steals": [card(p) for p in _draft.steals(picks)],
        "busts": [card(p) for p in _draft.busts(picks)],
        "outcome": outcome,
        "managers": managers,
        "value_years": value_years,
        "skipped_years": skipped_years,
        "picks": len(picks),
        "rookie_drafts": rookie_drafts,
        "starter_cutoffs": {
            "one_spot": full[-1].team_count if full else 0,
            "two_spots": 2 * full[-1].team_count if full else 0,
        },
    }


def gameday_rules() -> dict:
    """The pre-lock weather and injury thresholds, from `analytics.gameday`."""
    return _gameday.rules()


def clear_caches() -> None:
    """Forget every cached league computation.

    The caches are keyed by league pk, which is only safe while the data under
    the process doesn't change. Call this after re-seeding inside a running
    process, and between tests, where a rolled-back league's pk gets reused.
    """
    for fn in (league_totals, _complete_inputs, _odds_by_week, _luck_rows, model_calibration, draft_review):
        fn.cache_clear()


@lru_cache(maxsize=1)
def projection_backtest() -> dict | None:
    """The projection cross-validation, read from its results file (it is NFL-wide, not per league)."""
    if not BACKTEST_JSON.exists():
        return None
    data = _json.loads(BACKTEST_JSON.read_text())
    ros = data["targets"]["ros"]
    order = ["market_raw", "market", "tilt_raw", "tilt", "ridge", "usage", "huber_gd", "gbm"]
    labels = {
        "market_raw": "Market (published)", "market": "Market (recalibrated)", "tilt_raw": "Market + usage tilt",
        "tilt": "Recalibrated + usage tilt", "ridge": "Ridge regression", "usage": "Usage-only OLS",
        "huber_gd": "Huber (gradient descent)", "gbm": "Gradient boosting",
    }
    positions = ["ALL", "QB", "RB", "WR", "TE"]
    best = {pos: min(ros["by_position"][pos][m]["rmse"] for m in order if m in ros["by_position"][pos]) for pos in positions}
    rows = []
    for m in order:
        if m not in ros["by_position"]["ALL"]:
            continue
        rows.append({
            "model": labels[m], "key": m, "describe": data["models"].get(m, ""),
            "cells": [{"rmse": round(ros["by_position"][pos][m]["rmse"], 2),
                       "best": abs(ros["by_position"][pos][m]["rmse"] - best[pos]) < 1e-9} for pos in positions],
            "pairs": round(100 * ros["pair_accuracy"][m], 1) if m in ros["pair_accuracy"] else None,
        })
    return {"rows": rows, "positions": positions, "n": ros["n"], "n_pairs": ros["pair_accuracy"]["n_pairs"],
            "n_label": f"{ros['n']:,}", "n_pairs_label": f"{ros['pair_accuracy']['n_pairs']:,}",
            "counts": {pos: ros["by_position"][pos]["market"].get("n") for pos in positions},
            "seasons": data["seasons"], "cutoffs": data["cutoffs"], "filters": data["filters"],
            "tilt_weights": ros.get("tilt_raw_weights"), "scoring": data.get("scoring")}
