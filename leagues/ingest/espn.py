"""ESPN Fantasy Football provider.

Two era-specific quirks this handles so callers don't have to:

* `League.box_scores()` raises before 2019. Matchups are therefore rebuilt from
  `team.schedule` + `team.scores`, which are populated for every year back to
  the league's first season. Player-level detail (single-game records) is only
  possible from 2019 on.
* Division names, regular-season length, and playoff team count are per-season
  settings, not league constants -- they are read fresh for each year.
"""

from __future__ import annotations

import os

import requests
from espn_api.football import League
from espn_api.football.constant import PRO_TEAM_MAP

from .base import (
    DraftPickSnapshot,
    LeagueSnapshot,
    MatchupSnapshot,
    Person,
    PlayerSlot,
    SeasonSnapshot,
    TeamSnapshot,
    slot_rank,
)


HISTORY_URL = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/leagueHistory"

# ESPN's numeric lineup slots. Only needed for the pre-2019 fallback -- the
# library already resolves these for modern seasons.
SLOT_IDS = {
    0: "QB", 1: "TQB", 2: "RB", 3: "RB/WR", 4: "WR", 5: "WR/TE", 6: "TE", 7: "OP",
    8: "DT", 9: "DE", 10: "LB", 11: "DL", 12: "CB", 13: "S", 14: "DB", 15: "DP",
    16: "D/ST", 17: "K", 18: "P", 19: "HC", 20: "BE", 21: "IR", 23: "RB/WR/TE", 24: "ER",
}
# A player's `defaultPositionId` is a separate numbering from lineup slots --
# 1 is QB, but slot 1 is "TQB". Reading it through the slot table stored every
# pre-2019 QB as "TQB", WR as "RB/WR", TE as "WR" and K as "WR/TE".
POSITION_IDS = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 7: "P", 9: "DT", 10: "DE",
                11: "LB", 12: "CB", 13: "S", 14: "HC", 16: "D/ST"}
PRO_TEAM_IDS = {k: v for k, v in PRO_TEAM_MAP.items() if isinstance(k, int)}


def _player(entry: dict) -> dict:
    return (entry.get("playerPoolEntry") or {}).get("player") or {}


def _weekly_points(entry: dict, week: int, projected: bool = False) -> float:
    """Actual (statSourceId 0) or projected (1) points for one week.

    Returns 0.0 when ESPN has no stat line -- true for 2013-2017, where the
    roster is served but the per-player scoring is not.
    """
    source = 1 if projected else 0
    for stat in _player(entry).get("stats") or []:
        if stat.get("scoringPeriodId") == week and stat.get("statSourceId") == source:
            return round(stat.get("appliedTotal") or 0.0, 2)
    return 0.0


class ESPNProvider:
    name = "espn"

    def __init__(self, espn_s2: str | None = None, swid: str | None = None, all_weeks: bool = False):
        self.espn_s2 = espn_s2 or os.getenv("ESPN_S2")
        self.swid = swid or os.getenv("ESPN_SWID")
        self.all_weeks = all_weeks
        self._league_id: str | int = ""

    # -- public ---------------------------------------------------------

    def fetch_season(self, external_id: str, year: int) -> SeasonSnapshot:
        self._league_id = external_id
        lg = League(
            league_id=int(external_id),
            year=year,
            espn_s2=self.espn_s2,
            swid=self.swid,
        )
        settings = lg.settings
        reg_weeks = int(getattr(settings, "reg_season_count", 0) or 0)

        season = SeasonSnapshot(
            year=year,
            league_name=getattr(settings, "name", "") or "",
            team_count=len(lg.teams),
            reg_season_weeks=reg_weeks,
            playoff_team_count=int(getattr(settings, "playoff_team_count", 0) or 0),
            divisions={
                str(k): v for k, v in (getattr(settings, "division_map", {}) or {}).items()
            },
            teams=[self._team(t) for t in lg.teams],
        )
        season.matchups = self._matchups(lg.teams, reg_weeks)
        self._attach_final_rosters(lg, season)
        self._attach_draft(lg, season)
        return season

    def fetch_league(
        self, slug: str, name: str, external_id: str, years: list[int]
    ) -> LeagueSnapshot:
        snapshot = LeagueSnapshot(
            slug=slug, name=name, provider=self.name, external_id=str(external_id)
        )
        for year in years:
            snapshot.seasons.append(self.fetch_season(external_id, year))
        return snapshot

    def probe_first_season(self, external_id: str, earliest: int, latest: int) -> int | None:
        """Walk forward from `earliest` and return the first year that exists."""
        for year in range(earliest, latest + 1):
            try:
                League(
                    league_id=int(external_id),
                    year=year,
                    espn_s2=self.espn_s2,
                    swid=self.swid,
                )
                return year
            except Exception:
                continue
        return None

    # -- internals ------------------------------------------------------

    def _roster_weeks(self, season: SeasonSnapshot) -> list[int]:
        """Which weeks to pull lineups for.

        Playoff weeks by default -- enough for the bracket. Set
        `roster_weeks: "all"` in the league config to pull every week, which is
        what the record book needs to show the lineup behind a blowout or a
        high score from week seven.
        """
        if self.all_weeks and season.matchups:
            return sorted({m.week for m in season.matchups})
        weeks = {m.week for m in season.matchups if m.is_playoff}
        if season.matchups:
            weeks.add(max(m.week for m in season.matchups))
        return sorted(weeks)

    def _attach_draft(self, lg, season: SeasonSnapshot) -> None:
        _espn_draft(lg, season)

    def _attach_final_rosters(self, lg, season: SeasonSnapshot) -> None:
        """Lineups for each playoff week and the last week played.

        `box_scores` covers 2019+. Before that the library refuses, but ESPN's
        `leagueHistory` endpoint still serves `mRoster`, so older seasons fall
        back to that. What you get varies by era:

        * 2019+  — lineup slots and per-player points.
        * 2018   — same, via the fallback.
        * ≤2017  — lineup slots and player names, but ESPN returns no per-player
                   weekly points, so those columns stay empty rather than zero.
        """
        weeks = self._roster_weeks(season)
        if not weeks:
            return
        by_team = {t.team_id: t for t in season.teams}

        for week in weeks:
            try:
                boxes = lg.box_scores(week)
            except Exception:
                self._attach_historical_rosters(season, week)
                continue
            for box in boxes:
                for team, lineup in (
                    (getattr(box, "home_team", None), getattr(box, "home_lineup", None)),
                    (getattr(box, "away_team", None), getattr(box, "away_lineup", None)),
                ):
                    team_id = getattr(team, "team_id", None)
                    if team_id is None or team_id not in by_team or not lineup:
                        continue
                    by_team[team_id].rosters[str(week)] = [
                        PlayerSlot(
                            slot=(getattr(p, "slot_position", "") or "").strip(),
                            player_name=(getattr(p, "name", "") or "").strip(),
                            position=(getattr(p, "position", "") or "").strip(),
                            pro_team=(getattr(p, "proTeam", "") or "").strip(),
                            points=round(getattr(p, "points", 0.0) or 0.0, 2),
                            projected=round(getattr(p, "projected_points", 0.0) or 0.0, 2),
                        )
                        for p in lineup
                    ]
        self._finish_rosters(season, weeks)

    @staticmethod
    def _finish_rosters(season: SeasonSnapshot, weeks: list[int]) -> None:
        """Sort each lineup into reading order and record which weeks we got."""
        for team in season.teams:
            for week, slots in team.rosters.items():
                team.rosters[week] = sorted(slots, key=lambda p: slot_rank(p.slot))
        got = sorted({int(w) for t in season.teams for w in t.rosters})
        season.roster_weeks = got
        season.final_roster_week = got[-1] if got else None

    def _attach_historical_rosters(self, season: SeasonSnapshot, week: int) -> None:
        """Pre-2019 lineups, straight from ESPN's leagueHistory endpoint."""
        try:
            response = requests.get(
                f"{HISTORY_URL}/{self._league_id}",
                params={"seasonId": season.year, "view": "mRoster", "scoringPeriodId": week},
                cookies={"espn_s2": self.espn_s2 or "", "SWID": self.swid or ""},
                timeout=30,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception:
            return

        payload = payload[0] if isinstance(payload, list) else payload
        by_team = {t.team_id: t for t in season.teams}

        for raw_team in payload.get("teams") or []:
            team = by_team.get(raw_team.get("id"))
            entries = (raw_team.get("roster") or {}).get("entries") or []
            if team is None or not entries:
                continue
            team.rosters[str(week)] = [
                PlayerSlot(
                    slot=SLOT_IDS.get(entry.get("lineupSlotId"), "?"),
                    player_name=(_player(entry).get("fullName") or "").strip(),
                    position=POSITION_IDS.get(_player(entry).get("defaultPositionId"), ""),
                    pro_team=PRO_TEAM_IDS.get(_player(entry).get("proTeamId"), ""),
                    points=_weekly_points(entry, week),
                    projected=_weekly_points(entry, week, projected=True),
                )
                for entry in entries
            ]

    def _team(self, t) -> TeamSnapshot:
        return TeamSnapshot(
            team_id=t.team_id,
            name=(t.team_name or "").strip(),
            abbrev=(getattr(t, "team_abbrev", "") or "").strip(),
            logo_url=getattr(t, "logo_url", "") or "",
            wins=t.wins or 0,
            losses=t.losses or 0,
            ties=getattr(t, "ties", 0) or 0,
            points_for=round(t.points_for or 0.0, 2),
            points_against=round(t.points_against or 0.0, 2),
            regular_standing=getattr(t, "standing", 0) or 0,
            final_standing=getattr(t, "final_standing", 0) or 0,
            division_id=getattr(t, "division_id", None),
            division_name=getattr(t, "division_name", "") or "",
            owners=[self._person(o) for o in (getattr(t, "owners", None) or [])],
        )

    @staticmethod
    def _person(owner) -> Person:
        # Modern seasons return a dict; very old ones can return a bare string.
        if isinstance(owner, str):
            return Person(uid=owner, display_name=owner)
        return Person(
            uid=(owner.get("id") or owner.get("displayName") or "").strip(),
            display_name=(owner.get("displayName") or "").strip(),
            first_name=(owner.get("firstName") or "").strip(),
            last_name=(owner.get("lastName") or "").strip(),
        )

    @staticmethod
    def _matchups(teams, reg_weeks: int) -> list[MatchupSnapshot]:
        """Rebuild the schedule from both sides, deduping each pairing."""
        seen: set[tuple[int, int, int]] = set()
        out: list[MatchupSnapshot] = []

        for team in teams:
            schedule = getattr(team, "schedule", None) or []
            scores = getattr(team, "scores", None) or []
            for idx, opponent in enumerate(schedule):
                if opponent is None or idx >= len(scores):
                    continue
                week = idx + 1
                opp_id = getattr(opponent, "team_id", None)
                if opp_id is None or opp_id == team.team_id:
                    continue

                key = (week, *sorted((team.team_id, opp_id)))
                if key in seen:
                    continue

                opp_schedule = getattr(opponent, "schedule", None) or []
                opp_scores = getattr(opponent, "scores", None) or []
                # Opponents don't always face each other in the same slot.
                opp_idx = next(
                    (
                        i
                        for i, o in enumerate(opp_schedule)
                        if getattr(o, "team_id", None) == team.team_id and i == idx
                    ),
                    idx,
                )
                if opp_idx >= len(opp_scores):
                    continue

                home_score = round(scores[idx] or 0.0, 2)
                away_score = round(opp_scores[opp_idx] or 0.0, 2)
                if home_score == 0 and away_score == 0:
                    continue  # unplayed / future week

                seen.add(key)
                out.append(
                    MatchupSnapshot(
                        week=week,
                        home_team_id=team.team_id,
                        away_team_id=opp_id,
                        home_score=home_score,
                        away_score=away_score,
                        is_playoff=bool(reg_weeks and week > reg_weeks),
                    )
                )

        out.sort(key=lambda m: (m.week, m.home_team_id))
        return out


def _espn_draft(lg, season: SeasonSnapshot) -> None:
    """Draft board, which ESPN serves for every season back to the first.

    `espn_api` resolves player ids to names through its own per-season player
    map, so this works in the leagueHistory era too -- 2013 returns Adrian
    Peterson at 1.1, not a bare id.

    Position is deliberately left blank here. ESPN's Pick carries none, and
    asking the player endpoint per pick is ~192 requests a season; the seed
    fills it from the lineup data already on disk instead.
    """
    picks = getattr(lg, "draft", None) or []
    if not picks:
        return

    rounds = max((int(getattr(p, "round_num", 0) or 0) for p in picks), default=0)
    auction = any(float(getattr(p, "bid_amount", 0) or 0) > 0 for p in picks)
    season.draft_type = "auction" if auction else "snake"
    season.draft_rounds = rounds

    for pick in picks:
        team = getattr(pick, "team", None)
        team_id = int(getattr(team, "team_id", 0) or 0)
        if not team_id:
            continue
        round_num = int(getattr(pick, "round_num", 0) or 0)
        slot = int(getattr(pick, "round_pick", 0) or 0)
        season.draft.append(
            DraftPickSnapshot(
                overall=(round_num - 1) * season.team_count + slot,
                round_num=round_num,
                slot=slot,
                team_id=team_id,
                player_name=(getattr(pick, "playerName", "") or "").strip(),
                bid_amount=float(getattr(pick, "bid_amount", 0) or 0),
                is_keeper=bool(getattr(pick, "keeper_status", False)),
            )
        )
    season.draft.sort(key=lambda p: p.overall)
