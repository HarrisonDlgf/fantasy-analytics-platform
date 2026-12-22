"""Draft look-back: what each round returns, who found value, and whether
draft day decides the season.

Pure functions over plain records, so the math is testable without Django.
`leagues/stats.py` gathers the records from the database and calls these.

Value is measured within a position rather than in raw points. A quarterback
outscores a receiver almost every week, so ranking picks by raw points calls
every mid-round QB a steal. Instead each pick is placed twice: the order he was
taken at his position ("the 12th RB off the board") and where he finished at it
("RB3"). A steal climbs that ladder; a bust falls down it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import correlation, mean, median

# Lineup spots per team. A "starter-level" season is a finish inside
# spots x teams at the position: top 12 QB/TE/K/D/ST, top 24 RB/WR in a
# 12-team league.
STARTER_SPOTS = {"QB": 1, "RB": 2, "WR": 2, "TE": 1, "K": 1, "D/ST": 1, "DEF": 1}
SKILL_POSITIONS = ("QB", "RB", "WR", "TE")


@dataclass
class Pick:
    year: int
    team: object           # opaque key; the app passes a TeamSeason
    round: int
    overall: int
    player: str
    position: str
    points: float          # regular-season points while on a roster in the league
    finish: int | None     # positional rank by those points; None = never rostered
    team_count: int = 12
    taken: int = field(default=0)  # nth player at his position taken in that draft

    @property
    def hit(self) -> bool:
        spots = STARTER_SPOTS.get(self.position, 1) * self.team_count
        return self.finish is not None and self.finish <= spots


def positional_finish(season_points: dict[str, tuple[str, float]]) -> dict[str, int]:
    """Rank every rostered player within his position by season points (1 = best).

    `season_points` maps player -> (position, points). Ties keep input order.
    """
    by_pos: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for player, (pos, pts) in season_points.items():
        by_pos[pos].append((pts, player))
    ranks = {}
    for rows in by_pos.values():
        rows.sort(key=lambda r: -r[0])
        for i, (_, player) in enumerate(rows, start=1):
            ranks[player] = i
    return ranks


def tag_draft_order(picks: list[Pick]) -> None:
    """Set `taken`: the nth player at his position drafted that year."""
    counts: Counter = Counter()
    for p in sorted(picks, key=lambda p: (p.year, p.overall)):
        counts[(p.year, p.position)] += 1
        p.taken = counts[(p.year, p.position)]


def round_summary(picks: list[Pick]) -> list[dict]:
    """Median points, starter-level rate and the usual position, round by round."""
    rounds: dict[int, list[Pick]] = defaultdict(list)
    for p in picks:
        rounds[p.round].append(p)
    out = []
    for rnd in sorted(rounds):
        rows = rounds[rnd]
        pos, count = Counter(p.position for p in rows if p.position).most_common(1)[0]
        out.append({
            "round": rnd,
            "picks": len(rows),
            "median_points": round(median(p.points for p in rows)),
            "hit_pct": round(100 * sum(p.hit for p in rows) / len(rows)),
            "top_position": pos,
            "top_position_pct": round(100 * count / len(rows)),
        })
    return out


def steals(picks: list[Pick], n: int = 8) -> list[Pick]:
    """Skill-position picks that finished furthest above where they were taken."""
    pool = [p for p in picks if p.position in SKILL_POSITIONS and p.finish is not None]
    return sorted(pool, key=lambda p: (-(p.taken - p.finish), p.overall))[:n]


def busts(picks: list[Pick], rounds: int = 3, n: int = 8) -> list[Pick]:
    """Early skill-position picks that finished furthest below where they were taken.

    A player nobody rostered all season ranks below everyone who was.
    """
    pool = [p for p in picks if p.position in SKILL_POSITIONS and p.round <= rounds]

    def drop(p: Pick) -> float:
        return (p.finish if p.finish is not None else float("inf")) - p.taken

    return sorted(pool, key=lambda p: (-drop(p), p.overall))[:n]


def slot_summary(rows: list[tuple[int, float, bool, bool]]) -> dict | None:
    """Does draft position matter? `rows` is (slot, win pct, made playoffs, won title).

    Returns per-slot averages and the correlation between slot and win pct
    (negative = earlier picks win more).
    """
    if len(rows) < 3:
        return None
    by_slot: dict[int, list] = defaultdict(list)
    for row in rows:
        by_slot[row[0]].append(row)
    slots = []
    for slot in sorted(by_slot):
        group = by_slot[slot]
        slots.append({
            "slot": slot,
            "drafts": len(group),
            "win_pct": round(100 * mean(r[1] for r in group)),
            "playoff_pct": round(100 * sum(r[2] for r in group) / len(group)),
            "titles": sum(r[3] for r in group),
        })
    xs, ys = [r[0] for r in rows], [r[1] for r in rows]
    r = correlation(xs, ys) if len(set(xs)) > 1 and len(set(ys)) > 1 else 0.0
    return {"slots": slots, "r": round(r, 2), "n": len(rows)}


def draft_vs_finish(teams: list[tuple[int, object, float, int, bool, bool]]) -> dict | None:
    """How far does the best draft go? `teams` is (year, team, drafted points,
    regular-season standing, made playoffs, won title), one row per team-season.

    Returns the best draft of each year with its outcome, and the correlation
    between draft rank and regular-season standing (positive = better drafts
    finish higher).
    """
    by_year: dict[int, list] = defaultdict(list)
    for row in teams:
        by_year[row[0]].append(row)
    if not by_year:
        return None
    best, ranks = [], []
    for year in sorted(by_year):
        rows = sorted(by_year[year], key=lambda r: -r[2])
        for rank, row in enumerate(rows, start=1):
            ranks.append((rank, row[3], row[1]))
        top = rows[0]
        best.append({"year": year, "team": top[1], "points": round(top[2]),
                     "standing": top[3], "made": top[4], "champion": top[5]})
    xs, ys = [r[0] for r in ranks], [r[1] for r in ranks]
    r = correlation(xs, ys) if len(set(xs)) > 1 and len(set(ys)) > 1 else 0.0
    return {
        "best": best,
        "best_made": sum(b["made"] for b in best),
        "best_titles": sum(b["champion"] for b in best),
        "seasons": len(best),
        "r": round(r, 2),
        "ranks": ranks,
    }
