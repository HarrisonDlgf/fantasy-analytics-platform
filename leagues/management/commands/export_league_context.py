"""Write a self-contained Markdown snapshot of a Sleeper league.

    ACTIVE_LEAGUE=nightowl python manage.py export_league_context
    python manage.py export_league_context --league nightowl --out context/

Built for pasting into a chat that has no API access, so everything it might
need has to be *in the file*: settings, every roster with ages, traded rookie
picks, standings, and recent transactions. Player ids are resolved to names
here because an id is useless to a reader.

Sleeper only. ESPN leagues need credentials and a different shape.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import requests
from django.conf import settings as dj_settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config

API = "https://api.sleeper.app/v1"
SLOT_LABEL = {"SUPER_FLEX": "SFLEX", "FLEX": "FLEX", "BN": "BN"}
POS_ORDER = ["QB", "RB", "WR", "TE", "K", "DEF"]


class Command(BaseCommand):
    help = "Export a Markdown context snapshot of a Sleeper league."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument("--out", default="context")
        parser.add_argument("--me", default=None, help="Sleeper display name to mark as 'my team'.")

    # -- http ------------------------------------------------------------

    def get(self, path):
        r = requests.get(f"{API}/{path}", timeout=45)
        r.raise_for_status()
        return r.json()

    def handle(self, *args, **opts):
        slug = opts["league"] or dj_settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)
        if cfg.get("provider") != "sleeper":
            raise CommandError(
                f"'{slug}' is a {cfg.get('provider')} league. This exporter is Sleeper-only — "
                "ESPN leagues need cookie auth and a different payload shape."
            )
        lid = str(cfg["external_id"])

        try:
            state = self.get("state/nfl")
            league = self.get(f"league/{lid}")
        except requests.RequestException as exc:
            raise CommandError(f"Could not reach the Sleeper API for league {lid}: {exc}")
        if not league:
            raise CommandError(f"Sleeper returned nothing for league id {lid}.")

        users = {u["user_id"]: u for u in self.get(f"league/{lid}/users")}
        rosters = self.get(f"league/{lid}/rosters")
        players = self.get("players/nfl") or {}
        try:
            traded = self.get(f"league/{lid}/traded_picks") or []
        except requests.RequestException:
            traded = []

        transactions = []
        for week in range(1, 4):
            try:
                transactions += self.get(f"league/{lid}/transactions/{week}") or []
            except requests.RequestException:
                break

        prev = self._previous_season(league)

        me = opts["me"] or self._me_from_config(cfg, users)
        text = self._render(
            cfg, league, state, users, rosters, players, traded, transactions, prev, me
        )

        out_dir = Path(dj_settings.BASE_DIR) / opts["out"]
        out_dir.mkdir(parents=True, exist_ok=True)
        name = (league.get("name") or slug).lower().replace(" ", "-")
        path = out_dir / f"league-context-{name}.md"
        path.write_text(text)
        self.stdout.write(self.style.SUCCESS(f"Wrote {path} ({len(text.split())} words)"))

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _me_from_config(cfg, users) -> str | None:
        """The uid the league config labels as the site's owner (`identity.me`)."""
        uid = (cfg.get("identity") or {}).get("me")
        if uid and uid in users:
            return users[uid].get("display_name")
        return None

    def _previous_season(self, league) -> dict | None:
        prev_id = league.get("previous_league_id")
        if not prev_id:
            return None
        try:
            payload = self.get(f"league/{prev_id}")
            return {
                "league": payload,
                "rosters": self.get(f"league/{prev_id}/rosters"),
                "users": {u["user_id"]: u for u in self.get(f"league/{prev_id}/users")},
            }
        except requests.RequestException:
            return None

    @staticmethod
    def _player(players, pid):
        p = players.get(str(pid)) or {}
        name = (p.get("full_name")
                or f"{p.get('first_name','')} {p.get('last_name','')}".strip()
                or str(pid))
        return {
            "name": name,
            "pos": (p.get("position") or "?").strip(),
            "team": (p.get("team") or "FA").strip(),
            "age": p.get("age"),
            "exp": p.get("years_exp"),
            "status": (p.get("injury_status") or "").strip(),
        }

    @staticmethod
    def _scoring_label(scoring: dict) -> str:
        rec = float(scoring.get("rec") or 0)
        base = {0.0: "Non-PPR", 0.5: "Half-PPR", 1.0: "Full PPR"}.get(rec, f"{rec} pts per reception")
        te = float(scoring.get("bonus_rec_te") or 0)
        if te:
            base += f", TE premium (+{te} per TE reception)"
        return base

    # -- rendering -------------------------------------------------------

    def _render(self, cfg, league, state, users, rosters, players, traded, transactions, prev, me):
        s = league.get("settings") or {}
        scoring = league.get("scoring_settings") or {}
        slots = league.get("roster_positions") or []
        starters = [x for x in slots if x != "BN"]
        bench = slots.count("BN")
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        real = {
            uid: name
            for uid, name in ((cfg.get("identity") or {}).get("name_overrides") or {}).items()
            if not uid.startswith("_")
        }
        by_roster = {}
        for r in rosters:
            uid = r.get("owner_id") or ""
            u = users.get(uid) or {}
            handle = u.get("display_name") or ""
            by_roster[r["roster_id"]] = {
                "roster": r,
                # Real names where the league config knows them; a chat reading
                # this shouldn't have to decode "jvale04".
                "manager": real.get(uid) or handle or f"Unowned (roster {r['roster_id']})",
                "handle": handle,
                "team": (u.get("metadata") or {}).get("team_name") or "",
                "is_me": bool(me and handle == me),
            }
        mine = next((v for v in by_roster.values() if v["is_me"]), None)

        L = []
        A = L.append
        A(f"# {league.get('name')} — league context")
        A("")
        A(f"**Last updated:** {stamp}  ")
        A(f"**Snapshot of:** {league.get('season')} season, "
          f"NFL {state.get('season_type')} week {state.get('display_week') or state.get('week')}  ")
        A(f"**Sleeper league id:** `{league.get('league_id')}`  ")
        if me:
            label = mine["manager"] if mine else me
            A(f"**My team:** {label} (@{me})"
              + (f" — \"{mine['team']}\"" if mine and mine["team"] else "") + "  ")
        A("")
        A("> This file is a point-in-time snapshot. Records, rosters and available "
          "players change; re-export before relying on it for anything time-sensitive.")
        A("")
        A("---")
        A("")

        # -- settings
        A("## League settings")
        A("")
        fmt = {0: "Redraft", 1: "Keeper", 2: "Dynasty"}.get(s.get("type"), "Unknown")
        sf = "SUPER_FLEX" in slots
        A(f"- **Format:** {fmt}{' superflex' if sf else ''}")
        A(f"- **Teams:** {league.get('total_rosters')}")
        A(f"- **Scoring:** {self._scoring_label(scoring)}")
        A(f"- **Starting lineup ({len(starters)}):** "
          + ", ".join(SLOT_LABEL.get(x, x) for x in starters))
        A(f"- **Bench:** {bench} | **Taxi:** {s.get('taxi_slots') or 0} | "
          f"**IR:** {s.get('reserve_slots') or 0}")
        A(f"- **Total roster spots:** {len(slots)} active"
          f" + {s.get('taxi_slots') or 0} taxi + {s.get('reserve_slots') or 0} IR")
        A(f"- **Playoffs:** {s.get('playoff_teams')} of {league.get('total_rosters')} teams, "
          f"starting week {s.get('playoff_week_start')}")
        waiver = {0: "rolling priority", 1: "reverse standings", 2: "FAAB"}.get(s.get("waiver_type"), "unknown")
        A(f"- **Waivers:** {waiver}"
          + (f", ${s.get('waiver_budget')} FAAB per season" if s.get("waiver_type") == 2 else ""))
        A(f"- **Trade deadline:** week {s.get('trade_deadline')}")
        if s.get("type") == 2:
            A("- **Keepers:** not applicable — dynasty rosters carry over in full; "
              "the draft is rookies and free agents only.")
        A("")

        A("### Scoring detail")
        A("")
        A("| Category | Points |")
        A("|---|--:|")
        for key, label in (
            ("pass_yd", "Passing yard"), ("pass_td", "Passing TD"), ("pass_int", "Interception"),
            ("rush_yd", "Rushing yard"), ("rush_td", "Rushing TD"),
            ("rec", "Reception"), ("rec_yd", "Receiving yard"), ("rec_td", "Receiving TD"),
            ("bonus_rec_te", "TE reception bonus"), ("fum_lost", "Fumble lost"),
        ):
            if key in scoring:
                A(f"| {label} | {scoring[key]} |")
        A("")
        A("---")
        A("")
        self._roster_sections(A, league, by_roster, mine, players, s)
        self._depth_section(A, by_roster, players)
        self._picks_section(A, traded, by_roster, league)
        self._standings_section(A, prev)
        self._transactions_section(A, transactions, by_roster, players)
        return "\n".join(L) + "\n"

    def _roster_rows(self, roster, players):
        """Players grouped by position, tagged with lineup status."""
        starters = [str(x) for x in (roster.get("starters") or []) if x and x != "0"]
        taxi = {str(x) for x in (roster.get("taxi") or [])}
        ir = {str(x) for x in (roster.get("reserve") or [])}
        out = {}
        for pid in (roster.get("players") or []):
            p = self._player(players, pid)
            if str(pid) in taxi:
                p["slot"] = "Taxi"
            elif str(pid) in ir:
                p["slot"] = "IR"
            elif str(pid) in starters:
                p["slot"] = "Starter"
            else:
                p["slot"] = "Bench"
            out.setdefault(p["pos"], []).append(p)
        for rows in out.values():
            rows.sort(key=lambda r: ({"Starter": 0, "Bench": 1, "Taxi": 2, "IR": 3}[r["slot"]],
                                     -(r["age"] or 0)))
        return out

    def _roster_block(self, A, entry, players, heading_level="###"):
        r = entry["roster"]
        title = entry["manager"]
        if entry["team"]:
            title += f" — \"{entry['team']}\""
        if entry.get("handle") and entry["handle"] != entry["manager"]:
            title += f" (@{entry['handle']})"
        A(f"{heading_level} {title}")
        A("")
        st = r.get("settings") or {}
        A(f"*Record {st.get('wins',0)}-{st.get('losses',0)}"
          + (f"-{st['ties']}" if st.get("ties") else "")
          + f" · FAAB used ${st.get('waiver_budget_used',0)}*")
        A("")
        A("| Pos | Player | NFL | Age | Exp | Status |")
        A("|---|---|---|--:|--:|---|")
        groups = self._roster_rows(r, players)
        for pos in POS_ORDER + [p for p in sorted(groups) if p not in POS_ORDER]:
            for p in groups.get(pos, []):
                flag = f"{p['slot']}" + (f", {p['status']}" if p["status"] else "")
                age = p["age"] if p["age"] is not None else "—"
                exp = p["exp"] if p["exp"] is not None else "—"
                A(f"| {p['pos']} | {p['name']} | {p['team']} | {age} | {exp} | {flag} |")
        A("")

    def _roster_sections(self, A, league, by_roster, mine, players, s):
        if mine:
            A("## My roster")
            A("")
            A("Ages and years of experience are included because they drive dynasty value "
              "as much as production does.")
            A("")
            self._roster_block(A, mine, players, "###")
            A("---")
            A("")
        A("## All rosters")
        A("")
        A(f"Every team in the league, for trade context. {league.get('total_rosters')} rosters.")
        A("")
        for entry in sorted(by_roster.values(), key=lambda e: e["manager"].lower()):
            if mine and entry is mine:
                continue
            self._roster_block(A, entry, players, "###")
        A("---")
        A("")

    def _depth_section(self, A, by_roster, players):
        """Roster counts by position -- who is thin where, at a glance."""
        A("## Positional depth by team")
        A("")
        A("Counts include bench, taxi and IR. Useful for spotting who is short "
          "at a position without reading every roster.")
        A("")
        A("| Manager | QB | RB | WR | TE | Other | Total |")
        A("|---|--:|--:|--:|--:|--:|--:|")
        for entry in sorted(by_roster.values(), key=lambda e: e["manager"].lower()):
            counts = {}
            for pid in (entry["roster"].get("players") or []):
                counts[self._player(players, pid)["pos"]] = counts.get(
                    self._player(players, pid)["pos"], 0) + 1
            other = sum(v for k, v in counts.items() if k not in ("QB", "RB", "WR", "TE"))
            total = sum(counts.values())
            star = " *(me)*" if entry["is_me"] else ""
            A(f"| {entry['manager']}{star} | {counts.get('QB',0)} | {counts.get('RB',0)} "
              f"| {counts.get('WR',0)} | {counts.get('TE',0)} | {other} | {total} |")
        A("")
        A("---")
        A("")

    def _picks_section(self, A, traded, by_roster, league):
        A("## Traded rookie picks")
        A("")
        if not traded:
            A("No rookie picks have been traded away from their original owner.")
            A("")
            A("---")
            A("")
            return
        A("Dynasty rookie picks that no longer sit with the team that originally owned them. "
          "Anything not listed is still held by its original owner.")
        A("")
        A("| Season | Round | Originally | Now held by |")
        A("|--:|--:|---|---|")
        def who(rid):
            e = by_roster.get(rid)
            return e["manager"] if e else f"roster {rid}"
        for p in sorted(traded, key=lambda x: (str(x.get("season")), x.get("round") or 0)):
            A(f"| {p.get('season')} | {p.get('round')} | {who(p.get('roster_id'))} "
              f"| {who(p.get('owner_id'))} |")
        A("")
        A("---")
        A("")

    def _standings_section(self, A, prev):
        A("## Last completed season")
        A("")
        if not prev:
            A("No previous season on record for this league.")
            A("")
            A("---")
            A("")
            return
        payload, rosters, users = prev["league"], prev["rosters"], prev["users"]
        A(f"Final regular-season standings for {payload.get('season')}, "
          "as a read on who is contending and who is rebuilding.")
        A("")
        A("| Manager | Record | Points for | Points against |")
        A("|---|---|--:|--:|")
        rows = []
        for r in rosters:
            st = r.get("settings") or {}
            u = users.get(r.get("owner_id") or "") or {}
            pf = float(f"{st.get('fpts',0)}.{st.get('fpts_decimal',0)}")
            pa = float(f"{st.get('fpts_against',0)}.{st.get('fpts_against_decimal',0)}")
            rows.append((st.get("wins", 0), pf, u.get("display_name") or "Unowned",
                         f"{st.get('wins',0)}-{st.get('losses',0)}", pf, pa))
        for _, _, name, rec, pf, pa in sorted(rows, key=lambda x: (-x[0], -x[1])):
            A(f"| {name} | {rec} | {pf:.2f} | {pa:.2f} |")
        A("")
        A("---")
        A("")

    def _transactions_section(self, A, transactions, by_roster, players):
        A("## Recent transactions")
        A("")
        done = [t for t in transactions if t.get("status") == "complete"]
        if not done:
            A("No completed transactions in the weeks queried.")
            A("")
            return
        A(f"{len(done)} completed moves from the most recent weeks, newest first.")
        A("")
        def who(rid):
            e = by_roster.get(rid)
            return e["manager"] if e else f"roster {rid}"
        def nm(pid):
            return self._player(players, pid)["name"]

        for t in sorted(done, key=lambda x: -(x.get("status_updated") or 0))[:60]:
            when = datetime.fromtimestamp(
                (t.get("status_updated") or 0) / 1000, timezone.utc
            ).strftime("%Y-%m-%d")
            kind = (t.get("type") or "").replace("_", " ")
            parties = ", ".join(who(r) for r in (t.get("roster_ids") or []))
            adds = t.get("adds") or {}
            drops = t.get("drops") or {}
            bits = []
            for pid, rid in adds.items():
                bits.append(f"{who(rid)} adds {nm(pid)}")
            for pid, rid in drops.items():
                bits.append(f"{who(rid)} drops {nm(pid)}")
            for pick in (t.get("draft_picks") or []):
                bits.append(
                    f"{who(pick.get('owner_id'))} gets {pick.get('season')} "
                    f"round {pick.get('round')} pick"
                )
            budget = t.get("waiver_budget") or []
            for b in budget:
                bits.append(f"${b.get('amount')} FAAB {who(b.get('sender'))} → {who(b.get('receiver'))}")
            A(f"- **{when} · {kind}** ({parties}): " + "; ".join(bits) if bits
              else f"- **{when} · {kind}** ({parties})")
        A("")
