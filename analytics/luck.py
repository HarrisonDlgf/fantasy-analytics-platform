"""How much of a record was the schedule?

Two standard measures, both computed from weekly scores alone.

**All-play (expected wins).** Each week, a team that outscored 9 of 11 rivals
would have beaten 9/11 of the league on average, so it earns 0.818 expected
wins. Summed over the season this is the record the team "deserved" against a
random schedule; ``luck = actual wins - expected wins``.

**Schedule swap.** Give team A every other team's schedule in turn and replay
the season with A's real scores. (Where that schedule had A playing B, A plays
B's opponent instead -- the one game A never could have had.) The spread of
those records shows how much the luck of the draw was worth.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass


@dataclass
class TeamLuck:
    team: str
    wins: float
    expected_wins: float
    luck: float
    schedule_wins: list[float]  # wins under every team's schedule, own first

    @property
    def schedule_min(self) -> float:
        return min(self.schedule_wins)

    @property
    def schedule_max(self) -> float:
        return max(self.schedule_wins)

    @property
    def schedule_rank(self) -> int:
        """1 = the real schedule was the kindest of all of them."""
        own = self.schedule_wins[0]
        return 1 + sum(1 for w in self.schedule_wins[1:] if w > own)


def _result(a: float, b: float) -> float:
    return 1.0 if a > b else 0.5 if a == b else 0.0


def season_luck(weeks: list[list[tuple[str, str, float, float]]]) -> list[TeamLuck]:
    """`weeks` lists each played regular-season week as (home, away, hs, as) games."""
    score: dict[int, dict[str, float]] = {}
    opponent: dict[int, dict[str, str]] = {}
    for w, games in enumerate(weeks):
        score[w], opponent[w] = {}, {}
        for home, away, hs, as_ in games:
            score[w][home], score[w][away] = hs, as_
            opponent[w][home], opponent[w][away] = away, home
    teams = sorted({t for w in score for t in score[w]})

    wins = defaultdict(float)
    expected = defaultdict(float)
    for w in score:
        for t, s in score[w].items():
            wins[t] += _result(s, score[w][opponent[w][t]])
            others = [x for x in score[w] if x != t]
            expected[t] += sum(_result(s, score[w][x]) for x in others) / len(others)

    out = []
    for a in teams:
        records = []
        for b in [a] + [t for t in teams if t != a]:
            total = 0.0
            for w in score:
                if a not in score[w] or b not in opponent[w]:
                    continue
                opp = opponent[w][b]
                if opp == a:
                    opp = b  # B's schedule had B playing A; A plays B instead
                total += _result(score[w][a], score[w][opp])
            records.append(total)
        out.append(TeamLuck(a, wins[a], round(expected[a], 2), round(wins[a] - expected[a], 2), records))
    return out
