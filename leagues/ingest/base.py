"""Provider-agnostic snapshot types.

Every provider (ESPN, Sleeper, ...) converts its own API into these dataclasses.
Everything downstream -- the JSON on disk, the seeder, the stats service -- only
ever sees this shape, so adding a league on a new platform means writing one
`Provider` and nothing else.

Identity note: people are keyed by `Person.uid`, a provider-stable id (ESPN's
SWID GUID, Sleeper's user_id) -- never by display name. Display names change
between seasons; the uid does not. That is what makes handle merges automatic.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Protocol


@dataclass(frozen=True)
class Person:
    uid: str
    display_name: str
    first_name: str = ""
    last_name: str = ""

    @property
    def real_name(self) -> str:
        full = f"{self.first_name} {self.last_name}".strip()
        return full or self.display_name


# The order a manager reads their own lineup in. Bench and IR trail the
# starters; anything unrecognised sits between the starters and the bench.
SLOT_ORDER = [
    "QB", "TQB", "RB", "WR", "TE", "RB/WR", "WR/TE", "RB/WR/TE", "SFLEX", "OP",
    "D/ST", "K", "P", "HC", "DL", "LB", "DB", "DP", "DT", "DE", "CB", "S",
]
BENCH_SLOTS = ("BE", "IR", "ER")


def repair_mojibake(text: str) -> str:
    """Undo a UTF-8-as-latin-1 decode, which is how ESPN serves old emoji names.

    "English Fruitð" is the bytes of a strawberry read one
    byte at a time. Only rewrites when the round-trip actually decodes, so a name
    that was always plain text is returned untouched. Bytes the platform already
    lost to U+FFFD are dropped rather than rendered as replacement boxes.
    """
    if not text or all(ord(c) < 0x80 for c in text):
        return text
    cleaned = text.replace("�", "")
    try:
        raw = cleaned.encode("latin-1")
    except UnicodeEncodeError:
        return cleaned.strip() or text
    # A truncated trailing sequence is common; decode what survived. Bytes that
    # were *already* U+FFFD before the bad decode reappear as one here, so strip
    # them on the way out too.
    out = raw.decode("utf-8", "ignore").replace("�", "").strip()
    return out or text


def slot_rank(slot: str) -> int:
    if slot == "BE":
        return 900
    if slot in ("IR", "ER"):
        return 901
    try:
        return SLOT_ORDER.index(slot)
    except ValueError:
        return 800


@dataclass(frozen=True)
class PlayerSlot:
    slot: str
    player_name: str
    position: str = ""
    pro_team: str = ""
    points: float = 0.0
    projected: float = 0.0

    @property
    def is_starter(self) -> bool:
        return self.slot not in BENCH_SLOTS


@dataclass
class TeamSnapshot:
    team_id: int
    name: str
    abbrev: str = ""
    logo_url: str = ""
    wins: int = 0
    losses: int = 0
    ties: int = 0
    points_for: float = 0.0
    points_against: float = 0.0
    regular_standing: int = 0
    final_standing: int = 0
    division_id: int | None = None
    division_name: str = ""
    owners: list[Person] = field(default_factory=list)
    rosters: dict[str, list[PlayerSlot]] = field(default_factory=dict)


@dataclass
class MatchupSnapshot:
    week: int
    home_team_id: int
    away_team_id: int
    home_score: float
    away_score: float
    is_playoff: bool = False


@dataclass
class DraftPickSnapshot:
    """One selection. `slot` is the pick's position within its round.

    `bid_amount` is only meaningful in an auction, and `is_keeper` marks a pick
    that was never really made -- a player held from the previous season who
    costs a pick to keep.
    """

    overall: int
    round_num: int
    slot: int
    team_id: int
    player_name: str
    position: str = ""
    pro_team: str = ""
    bid_amount: float = 0.0
    is_keeper: bool = False


@dataclass
class SeasonSnapshot:
    year: int
    final_roster_week: int | None = None
    roster_weeks: list[int] = field(default_factory=list)
    league_name: str = ""
    team_count: int = 0
    reg_season_weeks: int = 0
    playoff_team_count: int = 0
    divisions: dict[str, str] = field(default_factory=dict)
    teams: list[TeamSnapshot] = field(default_factory=list)
    matchups: list[MatchupSnapshot] = field(default_factory=list)
    # "snake", "linear" or "auction" -- the board is laid out from this rather
    # than assuming serpentine, because dynasty rookie drafts often aren't.
    draft_type: str = ""
    draft_rounds: int = 0
    draft: list[DraftPickSnapshot] = field(default_factory=list)


@dataclass
class LeagueSnapshot:
    slug: str
    name: str
    provider: str
    external_id: str
    seasons: list[SeasonSnapshot] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class Provider(Protocol):
    """Pulls raw league history and returns normalized snapshots."""

    name: str

    def fetch_season(self, external_id: str, year: int) -> SeasonSnapshot: ...
