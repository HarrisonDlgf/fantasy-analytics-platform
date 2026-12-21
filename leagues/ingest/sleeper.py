"""Sleeper provider.

Sleeper differs from ESPN in three ways that shape this code:

* **Each season is its own league id.** History is a linked list walked backwards
  via `previous_league_id`, rather than one id queried per year.
* **No auth.** The API is public, so there are no cookies to carry.
* **No real names.** Sleeper has `display_name` and an optional team name, and
  nothing else. `Person.uid` is the Sleeper `user_id`, which is stable across
  seasons, so identity still merges correctly -- but the real names in
  `identity.name_overrides` have to be supplied by hand.

Season totals are summed from the weekly matchups rather than read from
`roster.settings.fpts`, because that field is split across `fpts`/`fpts_decimal`
inconsistently between leagues and the weekly points are unambiguous.
"""

from __future__ import annotations

import requests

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

API = "https://api.sleeper.app/v1"
AVATARS = "https://sleeper.app/avatars/thumbs"
MAX_WEEK = 18


class SleeperProvider:
    name = "sleeper"

    def __init__(self, timeout: int = 30, all_weeks: bool = False):
        self.timeout = timeout
        self.all_weeks = all_weeks
        self._players: dict | None = None
        self._nfl_season: int | None = None

    # -- public ---------------------------------------------------------

    def fetch_league(
        self, slug: str, name: str, external_id: str, years: list[int] | None = None
    ) -> LeagueSnapshot:
        """Walk the whole `previous_league_id` chain from the current league."""
        snapshot = LeagueSnapshot(
            slug=slug, name=name, provider=self.name, external_id=str(external_id)
        )
        for season_id, payload in reversed(list(self._chain(external_id))):
            year = int(payload.get("season") or 0)
            if years and year not in years:
                continue
            snapshot.seasons.append(self._season(season_id, payload))
        return snapshot

    def fetch_season(self, external_id: str, year: int) -> SeasonSnapshot:
        for season_id, payload in self._chain(external_id):
            if int(payload.get("season") or 0) == year:
                return self._season(season_id, payload)
        raise ValueError(f"Sleeper league {external_id} has no {year} season.")

    def seasons_available(self, external_id: str) -> list[int]:
        return sorted(int(p.get("season") or 0) for _, p in self._chain(external_id))

    # -- internals ------------------------------------------------------

    def _get(self, path: str):
        response = requests.get(f"{API}/{path}", timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def _chain(self, league_id: str):
        """Yield (id, payload) newest-first, following previous_league_id."""
        seen = set()
        current = str(league_id)
        while current and current not in seen:
            seen.add(current)
            payload = self._get(f"league/{current}")
            if not payload:
                return
            yield current, payload
            current = payload.get("previous_league_id")

    def _season(self, league_id: str, payload: dict) -> SeasonSnapshot:
        settings = payload.get("settings") or {}
        year = int(payload.get("season") or 0)
        playoff_start = int(settings.get("playoff_week_start") or 0)
        # Sleeper counts the regular season as the weeks before the playoffs.
        reg_weeks = max(0, playoff_start - 1)

        users = {u["user_id"]: u for u in (self._get(f"league/{league_id}/users") or [])}
        rosters = self._get(f"league/{league_id}/rosters") or []

        teams: dict[int, TeamSnapshot] = {}
        for roster in rosters:
            roster_id = roster["roster_id"]
            user = users.get(roster.get("owner_id") or "")
            teams[roster_id] = TeamSnapshot(
                team_id=roster_id,
                name=self._team_name(user, roster_id),
                logo_url=self._avatar(user),
                owners=[self._person(user)] if user else [],
            )

        matchups, totals = self._matchups(league_id, reg_weeks, playoff_start)
        for roster_id, team in teams.items():
            team.points_for = round(totals[roster_id]["for"], 2)
            team.points_against = round(totals[roster_id]["against"], 2)
            team.wins = totals[roster_id]["w"]
            team.losses = totals[roster_id]["l"]
            team.ties = totals[roster_id]["t"]

        self._rank(teams, league_id, payload)

        season = SeasonSnapshot(
            year=year,
            league_name=payload.get("name") or "",
            team_count=len(teams),
            reg_season_weeks=reg_weeks,
            playoff_team_count=int(settings.get("playoff_teams") or 0),
            divisions=self._divisions(settings, rosters),
            teams=list(teams.values()),
            matchups=matchups,
        )
        self._attach_final_rosters(league_id, season, playoff_start)
        self._attach_draft(league_id, season)
        return season

    @staticmethod
    def _team_name(user: dict | None, roster_id: int) -> str:
        if not user:
            return f"Team {roster_id}"
        meta = user.get("metadata") or {}
        return (meta.get("team_name") or user.get("display_name") or "").strip() or f"Team {roster_id}"

    @staticmethod
    def _avatar(user: dict | None) -> str:
        """Sleeper stores an avatar hash; the thumbnail CDN path is derived."""
        avatar = (user or {}).get("avatar")
        return f"{AVATARS}/{avatar}" if avatar else ""

    @staticmethod
    def _person(user: dict) -> Person:
        # Sleeper exposes no real name, so display_name is all there is. The
        # uid is stable, so identity.name_overrides can supply the real one.
        return Person(
            uid=str(user["user_id"]),
            display_name=(user.get("display_name") or "").strip(),
        )

    def _matchups(self, league_id: str, reg_weeks: int, playoff_start: int):
        """Weekly results, plus running W-L-T and points per roster."""
        out: list[MatchupSnapshot] = []
        totals: dict[int, dict] = {}

        for week in range(1, MAX_WEEK + 1):
            try:
                entries = self._get(f"league/{league_id}/matchups/{week}") or []
            except requests.HTTPError:
                break
            if not entries:
                continue

            pairs: dict[int, list[dict]] = {}
            for entry in entries:
                if entry.get("matchup_id") is None:
                    continue
                pairs.setdefault(entry["matchup_id"], []).append(entry)

            for sides in pairs.values():
                if len(sides) != 2:
                    continue
                home, away = sides
                hp = round(home.get("points") or 0.0, 2)
                ap = round(away.get("points") or 0.0, 2)
                if hp == 0 and ap == 0:
                    continue  # not played

                for me, opp, mine, theirs in (
                    (home, away, hp, ap),
                    (away, home, ap, hp),
                ):
                    t = totals.setdefault(
                        me["roster_id"], {"for": 0.0, "against": 0.0, "w": 0, "l": 0, "t": 0}
                    )
                    t["for"] += mine
                    t["against"] += theirs
                    if week <= reg_weeks:
                        t["w"] += mine > theirs
                        t["l"] += mine < theirs
                        t["t"] += mine == theirs

                out.append(
                    MatchupSnapshot(
                        week=week,
                        home_team_id=home["roster_id"],
                        away_team_id=away["roster_id"],
                        home_score=hp,
                        away_score=ap,
                        is_playoff=bool(playoff_start and week >= playoff_start),
                    )
                )

        for entry in totals.values():
            entry["w"], entry["l"], entry["t"] = int(entry["w"]), int(entry["l"]), int(entry["t"])
        return out, _defaulted(totals)

    def _rank(self, teams: dict[int, TeamSnapshot], league_id: str, payload: dict) -> None:
        """Regular-season seed by record then points; final placing from the brackets.

        Both brackets matter. The winners bracket places 1..P, and the losers
        bracket places the rest — its `p` is a position *within* the consolation
        field, so it offsets by the playoff team count. Reading only the winners
        bracket leaves everyone who missed the playoffs sorted by regular-season
        record, which quietly ignores every consolation game they played.
        """
        ordered = sorted(
            teams.values(),
            key=lambda t: (-(t.wins + 0.5 * t.ties), -t.points_for),
        )
        for index, team in enumerate(ordered, start=1):
            team.regular_standing = index
            team.final_standing = index  # replaced below where a bracket says otherwise

        playoff_teams = int((payload.get("settings") or {}).get("playoff_teams") or 0)
        placings: dict[int, int] = {}
        for path, offset in (("winners_bracket", 0), ("losers_bracket", playoff_teams)):
            if offset and not playoff_teams:
                continue
            try:
                bracket = self._get(f"league/{league_id}/{path}") or []
            except requests.HTTPError:
                continue
            for game in bracket:
                winner, loser, place = game.get("w"), game.get("l"), game.get("p")
                if not place:
                    continue
                if winner in teams:
                    placings[winner] = offset + place
                if loser in teams:
                    placings[loser] = offset + place + 1
        if not placings:
            return

        # Teams knocked out before a placement game keep their relative order
        # and fill whatever ranks the brackets left over.
        taken = set(placings.values())
        spare = (r for r in range(1, len(teams) + 1) if r not in taken)
        for team in ordered:
            if team.team_id in placings:
                team.final_standing = placings[team.team_id]
            else:
                team.final_standing = next(spare, team.final_standing)

    @staticmethod
    def _divisions(settings: dict, rosters: list[dict]) -> dict[str, str]:
        count = int(settings.get("divisions") or 0)
        if not count:
            return {}
        names = {
            str(i): (settings.get(f"division_{i}") or f"Division {i}") for i in range(1, count + 1)
        }
        return names

    def _attach_final_rosters(
        self, league_id: str, season: SeasonSnapshot, playoff_start: int
    ) -> None:
        """Lineups for every playoff week plus the last week played, so each
        bracket game can show the teams that actually played it."""
        if not season.matchups:
            return
        if self.all_weeks:
            weeks = {m.week for m in season.matchups}
        else:
            weeks = {m.week for m in season.matchups if m.is_playoff}
            weeks.add(max(m.week for m in season.matchups))

        players = self._player_map()
        slots = self._roster_positions(league_id)
        by_team = {t.team_id: t for t in season.teams}
        # `players/nfl` is a live snapshot with no history in it, so a 2024
        # lineup would claim Aaron Rodgers played for Pittsburgh. Only the
        # season actually under way can be trusted for pro teams.
        live = season.year == self._current_nfl_season()

        for week in sorted(weeks):
            try:
                entries = self._get(f"league/{league_id}/matchups/{week}") or []
            except requests.HTTPError:
                continue
            for entry in entries:
                team = by_team.get(entry.get("roster_id"))
                if team is None:
                    continue
                points = entry.get("players_points") or {}
                starters = entry.get("starters") or []
                bench = [p for p in (entry.get("players") or []) if p not in starters]

                roster: list[PlayerSlot] = []
                for index, player_id in enumerate(starters):
                    roster.append(
                        self._slot(player_id, slots[index] if index < len(slots) else "FLEX",
                                   players, points, live)
                    )
                for player_id in bench:
                    roster.append(self._slot(player_id, "BE", players, points, live))
                team.rosters[str(week)] = sorted(roster, key=lambda p: slot_rank(p.slot))

        got = sorted({int(w) for t in season.teams for w in t.rosters})
        season.roster_weeks = got
        season.final_roster_week = got[-1] if got else None

    @staticmethod
    def _slot(
        player_id: str, slot: str, players: dict, points: dict, live: bool = True
    ) -> PlayerSlot:
        info = players.get(str(player_id)) or {}
        name = (
            info.get("full_name")
            or f"{info.get('first_name', '')} {info.get('last_name', '')}".strip()
            or str(player_id)
        )
        return PlayerSlot(
            slot=SLOT_ALIASES.get(slot, slot),
            player_name=name,
            position=(info.get("position") or "").strip(),
            pro_team=(info.get("team") or "").strip() if live else "",
            points=round(float(points.get(str(player_id)) or 0.0), 2),
        )

    def _roster_positions(self, league_id: str) -> list[str]:
        payload = self._get(f"league/{league_id}")
        return [p for p in (payload.get("roster_positions") or []) if p != "BN"]

    def _current_nfl_season(self) -> int:
        """The season Sleeper considers live, so historical pro teams stay blank."""
        if self._nfl_season is None:
            try:
                self._nfl_season = int((self._get("state/nfl") or {}).get("season") or 0)
            except (requests.HTTPError, ValueError):
                self._nfl_season = 0
        return self._nfl_season

    def _player_map(self) -> dict:
        """The full NFL player dictionary. ~5 MB, so fetched once per run."""
        if self._players is None:
            try:
                self._players = self._get("players/nfl") or {}
            except requests.HTTPError:
                self._players = {}
        return self._players


# Sleeper's slot names -> the labels the rest of the site uses.

    def _attach_draft(self, league_id: str, season: SeasonSnapshot) -> None:
        """The season's draft.

        Sleeper reports the type, and dynasty leagues use it honestly: a
        startup is a long snake, the rookie drafts that follow are a handful of
        linear rounds. Both are stored as-is so the board can say which it is
        rather than implying a 4-round draft was the whole thing.
        """
        try:
            drafts = self._get(f"league/{league_id}/drafts") or []
        except requests.HTTPError:
            return
        if not drafts:
            return
        draft = drafts[0]
        try:
            picks = self._get(f"draft/{draft['draft_id']}/picks") or []
        except requests.HTTPError:
            return
        if not picks:
            return

        season.draft_type = (draft.get("type") or "").strip()
        season.draft_rounds = int((draft.get("settings") or {}).get("rounds") or 0)
        for pick in picks:
            meta = pick.get("metadata") or {}
            name = " ".join(
                p for p in (meta.get("first_name"), meta.get("last_name")) if p
            ).strip()
            season.draft.append(
                DraftPickSnapshot(
                    overall=int(pick.get("pick_no") or 0),
                    round_num=int(pick.get("round") or 0),
                    slot=int(pick.get("draft_slot") or 0),
                    team_id=int(pick.get("roster_id") or 0),
                    player_name=name or str(pick.get("player_id") or ""),
                    position=(meta.get("position") or "").strip(),
                    pro_team=(meta.get("team") or "").strip(),
                    is_keeper=bool(pick.get("is_keeper")),
                )
            )
        season.draft.sort(key=lambda p: p.overall)


SLOT_ALIASES = {
    "FLEX": "RB/WR/TE",
    "SUPER_FLEX": "SFLEX",
    "REC_FLEX": "WR/TE",
    "DEF": "D/ST",
    "IDP_FLEX": "DP",
    "BN": "BE",
}


def _defaulted(totals: dict) -> dict:
    from collections import defaultdict

    out = defaultdict(lambda: {"for": 0.0, "against": 0.0, "w": 0, "l": 0, "t": 0})
    out.update(totals)
    return out
