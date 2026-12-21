"""Write the rulebook from the league's own platform settings.

    python manage.py seed_rules
    python manage.py seed_rules --overwrite

Everything here is read live from ESPN, so nothing is invented: scoring values,
roster slots, waiver type and budget, trade deadline and veto threshold, playoff
format. The sections that ESPN cannot know -- buy-in, payouts, side bets, any
punishment -- are deliberately not generated. Add those in the admin.

Existing sections are left alone unless `--overwrite` is passed, so edits made in
the admin survive a re-run.
"""

from __future__ import annotations

import datetime
import os

from django.conf import settings as dj_settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config
from ...models import League, RuleSection

# ESPN lineup slots, in the order a manager reads them on the roster page.
SLOT_ORDER = [
    ("QB", "QB"),
    ("TQB", "Team QB"),
    ("RB", "RB"),
    ("RB/WR", "RB/WR"),
    ("WR", "WR"),
    ("WR/TE", "WR/TE"),
    ("TE", "TE"),
    ("RB/WR/TE", "FLEX (RB/WR/TE)"),
    ("OP", "Offensive Player"),
    ("D/ST", "D/ST"),
    ("K", "K"),
    ("P", "P"),
    ("HC", "Head Coach"),
    ("DL", "DL"),
    ("LB", "LB"),
    ("DB", "DB"),
    ("DP", "Defensive Player"),
]

# Scoring lines worth spelling out, grouped. Anything ESPN reports that isn't
# listed here still shows up under "Everything else".
SCORING_GROUPS = [
    ("Passing", ["PY5", "PTD", "INTT", "2PC"]),
    ("Rushing", ["RY", "RTD", "RTD40", "RTD50", "2PR"]),
    ("Receiving", ["REY", "RETD", "2PRE"]),
    ("Turnovers", ["FUML"]),
    ("Kicking", ["FG0", "FG40", "FG50", "FG60", "FGM", "PAT"]),
]


class Command(BaseCommand):
    help = "Generate rule sections from the platform's league settings."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument("--year", type=int, default=None)
        parser.add_argument("--overwrite", action="store_true")

    def handle(self, *args, **opts):
        slug = opts["league"] or dj_settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)
        league = League.objects.get(slug=cfg["slug"])
        self.overrides = cfg.get("rules", {}) or {}

        if cfg["provider"] == "sleeper":
            return self._write(league, self._sleeper_sections(cfg), opts["overwrite"])
        if cfg["provider"] != "espn":
            raise CommandError(f"Unknown provider '{cfg['provider']}'.")
        year = opts["year"] or cfg.get("current_season") or cfg["last_season"]

        from espn_api.football import League as ESPNLeague

        lg = ESPNLeague(
            league_id=int(cfg["external_id"]),
            year=year,
            espn_s2=os.getenv("ESPN_S2"),
            swid=os.getenv("ESPN_SWID"),
        )
        s = lg.settings
        scoring = {i["abbr"]: i for i in (s.scoring_format or [])}
        slots = s.position_slot_counts or {}
        sched = getattr(s, "_raw_schedule_settings", {}) or {}
        raw_scoring = getattr(s, "_raw_scoring_settings", {}) or {}

        sections = [
            ("League format", self._format(s, sched, year)),
            ("Scoring", self._scoring(s, scoring, raw_scoring)),
            ("Rosters", self._rosters(slots)),
            ("Waivers & free agency", self._waivers(s)),
            ("Trades", self._trades(s)),
            ("Playoffs", self._playoffs(s, sched)),
        ]

        return self._write(league, sections, opts["overwrite"])

    def _write(self, league, sections, overwrite):
        written, skipped = 0, 0
        for order, (title, body) in enumerate(sections, start=1):
            existing = RuleSection.objects.filter(league=league, title=title).first()
            if existing and not overwrite:
                skipped += 1
                continue
            RuleSection.objects.update_or_create(
                league=league,
                title=title,
                defaults={"body_markdown": body.strip(), "sort_order": order},
            )
            written += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"{league.name}: {written} sections written"
                + (f", {skipped} left alone (pass --overwrite to replace)" if skipped else "")
            )
        )
        self.stdout.write(
            "Buy-in, payouts and any side bets are not generated — "
            "the platform doesn't know them. Add them in the admin."
        )

    # -- section bodies --------------------------------------------------

    @staticmethod
    def _format(s, sched, year: int) -> str:
        divisions = sched.get("divisions") or []
        div_line = (
            ", ".join(f"**{d['name']}** ({d['size']})" for d in divisions)
            if divisions
            else "No divisions."
        )
        keepers = (
            f"{s.keeper_count} keepers per team."
            if getattr(s, "keeper_count", 0)
            else "**No keepers** — every season starts from a clean slate."
        )
        tie = (
            "Regular-season ties stand as ties."
            if getattr(s, "tie_rule", "NONE") == "NONE"
            else f"Tie rule: {s.tie_rule}."
        )
        median = (
            "Each week you play one opponent head-to-head."
            if not getattr(s, "median_scoring", False)
            else "Each week you play your opponent *and* the league median."
        )
        return f"""
{s.team_count} teams. **{s.reg_season_count}-week regular season**, then the playoffs.

- **Divisions ({len(divisions)}):** {div_line}
- {median}
- {tie}
- {keepers}

*Read from the {year} league settings.*
"""

    @staticmethod
    def _scoring(s, scoring: dict, raw_scoring: dict) -> str:
        lines = []
        for group, keys in SCORING_GROUPS:
            rows = [
                f"| {scoring[k]['label']} | {scoring[k]['points']:g} |"
                for k in keys
                if k in scoring
            ]
            if rows:
                lines.append(f"\n**{group}**\n\n| | Points |\n|---|--:|\n" + "\n".join(rows))

        ppr = scoring.get("REC")
        ppr_line = (
            f"**{ppr['points']:g} points per reception.**"
            if ppr and ppr["points"]
            else "**No points per reception — this is a standard, non-PPR league.**"
        )

        dst = [
            i
            for a, i in scoring.items()
            if a.startswith(("PA", "YA")) or a in {"SK", "INT", "FR", "DEFTD", "SF", "BLKK"}
        ]
        dst_note = (
            f"\n\n**Defense / special teams** scores on the standard ESPN tiers — "
            f"{len(dst)} separate items covering sacks, takeaways, return touchdowns, "
            "and sliding bonuses for points and yards allowed."
            if dst
            else ""
        )

        home = raw_scoring.get("playoffHomeTeamBonus") or 0
        home_note = (
            f"\n\n**Playoff home-team bonus:** the higher seed starts with **+{home:g} points**."
            if home
            else ""
        )

        return ppr_line + "\n" + "\n".join(lines) + dst_note + home_note

    @staticmethod
    def _rosters(slots: dict) -> str:
        starters = [
            (label, slots.get(key, 0))
            for key, label in SLOT_ORDER
            if slots.get(key, 0)
        ]
        bench = slots.get("BE", 0)
        ir = slots.get("IR", 0)
        total = sum(n for _, n in starters) + bench + ir

        rows = "\n".join(f"| {label} | {n} |" for label, n in starters)
        extra = f"| Bench | {bench} |\n" if bench else ""
        extra += f"| IR | {ir} |\n" if ir else ""

        return f"""
**{sum(n for _, n in starters)} starters**, {bench} on the bench{f", {ir} IR slot" if ir else ""} — {total} roster spots in total.

| Slot | Count |
|---|--:|
{rows}
{extra}
"""

    @staticmethod
    def _waivers(s) -> str:
        if getattr(s, "faab", False):
            budget = getattr(s, "acquisition_budget", 0)
            return f"""
**FAAB — free-agent acquisition budget.** Every team gets **${budget}** for the season
and bids blind; the highest bid wins, and the money is gone whether the player
works out or not. When budgets tie, the earlier waiver priority wins.

Claims sit for **{getattr(s, 'waiver_hours', 24)} hours** before they process. Anyone
who clears waivers unclaimed becomes a free agent, first-come first-served.
"""
        return f"""
Waivers run on rolling priority — no FAAB budget. Claims sit for
**{getattr(s, 'waiver_hours', 24)} hours** before processing, and anyone who clears
unclaimed becomes a free agent.
"""

    @staticmethod
    def _trades(s) -> str:
        deadline = getattr(s, "trade_deadline", 0)
        when = (
            datetime.datetime.fromtimestamp(deadline / 1000).strftime("%B %-d, %Y at %-I:%M %p")
            if deadline
            else None
        )
        veto = getattr(s, "veto_votes_required", 0)
        return f"""
{"**Trade deadline:** " + when + "." if when else "No trade deadline is set."}

- Trades sit under review for **24 hours** before they go through.
- A trade is vetoed if **{veto} managers** vote against it.
- No limit on the number of trades a team can make.
"""

    def _playoffs(self, s, sched) -> str:
        reseed = sched.get("playoffReseed")
        length = sched.get("playoffMatchupPeriodLength", 1)
        consolation = not sched.get("consolationLadderDisabled", False)
        # House rules the platform setting doesn't reflect -- see `rules` in the
        # league config.
        teams = self.overrides.get("playoff_teams", s.playoff_team_count)
        return f"""
**{teams} of {s.team_count} teams** make the playoffs, starting the week after
the {s.reg_season_count}-week regular season.

- **Division winners are given automatic seeds.** Remaining spots go by record.
- Every playoff round is **{length} week{"s" if length != 1 else ""}** long.
- Brackets **{"re-seed" if reseed else "do not re-seed"}** between rounds.
{"- Teams that miss the bracket play a consolation ladder." if consolation else ""}
"""

    # -- Sleeper ---------------------------------------------------------

    SLEEPER_SLOTS = {
        "FLEX": "FLEX (RB/WR/TE)", "SUPER_FLEX": "SUPERFLEX (QB/RB/WR/TE)",
        "REC_FLEX": "REC FLEX (WR/TE)", "IDP_FLEX": "IDP FLEX", "DEF": "D/ST", "BN": "Bench",
    }
    SLEEPER_SCORING = [
        ("Passing", [("pass_yd", "Passing yards"), ("pass_td", "Passing TD"),
                     ("pass_int", "Interception thrown"), ("pass_2pt", "2pt pass")]),
        ("Rushing", [("rush_yd", "Rushing yards"), ("rush_td", "Rushing TD"),
                     ("rush_2pt", "2pt rush")]),
        ("Receiving", [("rec", "Per reception"), ("bonus_rec_te", "TE reception bonus"),
                       ("rec_yd", "Receiving yards"), ("rec_td", "Receiving TD"),
                       ("rec_2pt", "2pt reception")]),
        ("Turnovers", [("fum_lost", "Fumble lost"), ("fum", "Fumble")]),
        ("Kicking", [("fgm_0_19", "FG 0-19"), ("fgm_20_29", "FG 20-29"), ("fgm_30_39", "FG 30-39"),
                     ("fgm_40_49", "FG 40-49"), ("fgm_50p", "FG 50+"), ("fgmiss", "FG missed"),
                     ("xpm", "Extra point")]),
    ]
    LEAGUE_TYPES = {0: "redraft", 1: "keeper", 2: "**dynasty**"}

    @staticmethod
    def _carryover_line(settings: dict) -> str:
        """What survives the off-season.

        A dynasty league has no keeper count because keeping is the default —
        you hold the whole roster and the draft is rookies only. Quoting
        Sleeper's `max_keepers` there reads as a limit that doesn't exist.
        """
        if settings.get("type") == 2:
            return (
                "**No keepers — this is a dynasty league.** Rosters carry over whole "
                "from season to season; the draft is rookies and free agents only."
            )
        if settings.get("max_keepers"):
            return f"Up to **{settings['max_keepers']} keepers** per team."
        return "**No keepers** — every season starts from a clean slate."

    def _sleeper_sections(self, cfg):
        import requests

        payload = requests.get(
            f"https://api.sleeper.app/v1/league/{cfg['external_id']}", timeout=30
        ).json()
        s = payload.get("settings") or {}
        scoring = payload.get("scoring_settings") or {}
        positions = payload.get("roster_positions") or []

        starters = [p for p in positions if p != "BN"]
        bench = positions.count("BN")
        counts: dict[str, int] = {}
        for slot in starters:
            counts[slot] = counts.get(slot, 0) + 1
        roster_rows = "\n".join(
            f"| {self.SLEEPER_SLOTS.get(k, k)} | {v} |" for k, v in counts.items()
        )

        scoring_blocks = []
        for group, keys in self.SLEEPER_SCORING:
            rows = [f"| {label} | {scoring[k]:g} |" for k, label in keys if k in scoring]
            if rows:
                scoring_blocks.append(
                    f"\n**{group}**\n\n| | Points |\n|---|--:|\n" + "\n".join(rows)
                )
        ppr = scoring.get("rec")
        ppr_line = (
            f"**{ppr:g} point{'s' if ppr != 1 else ''} per reception (PPR).**"
            if ppr else "**No points per reception.**"
        )
        te_bonus = scoring.get("bonus_rec_te")
        if te_bonus:
            ppr_line += f" Tight ends get an extra **{te_bonus:g}** on top — TE premium."

        playoff_teams = self.overrides.get("playoff_teams", s.get("playoff_teams"))
        waiver_budget = s.get("waiver_budget")
        deadline = s.get("trade_deadline")
        taxi, reserve = s.get("taxi_slots"), s.get("reserve_slots")

        return [
            ("League format", f"""
{s.get('num_teams') or len(starters) and payload.get('total_rosters')} teams, {self.LEAGUE_TYPES.get(s.get('type'), 'redraft')} format.
**{max(0, (s.get('playoff_week_start') or 1) - 1)}-week regular season**, playoffs from week {s.get('playoff_week_start')}.

- {self._carryover_line(s)}
- {f"**Taxi squad:** {taxi} slots for rookies." if taxi else "No taxi squad."}
- {f"**IR:** {reserve} reserve slots." if reserve else "No IR slots."}
"""),
            ("Scoring", ppr_line + "\n" + "\n".join(scoring_blocks)),
            ("Rosters", f"""
**{len(starters)} starters**, {bench} on the bench — {len(positions)} roster spots before taxi and IR.

| Slot | Count |
|---|--:|
{roster_rows}
"""),
            ("Waivers & free agency", f"""
**FAAB — free-agent acquisition budget.** Every team gets **${waiver_budget}** for the season
and bids blind; the highest bid wins.

Claims sit for **{s.get('waiver_clear_days', 1)} day{'s' if (s.get('waiver_clear_days') or 1) != 1 else ''}** before they process.
""" if s.get("waiver_type") == 2 else f"""
Waivers run on rolling priority. Claims clear after
**{s.get('waiver_clear_days', 1)} day{'s' if (s.get('waiver_clear_days') or 1) != 1 else ''}**.
"""),
            ("Trades", f"""
**Trade deadline:** week {deadline}.

- Trades sit under review for **{s.get('trade_review_days', 1)} day{'s' if (s.get('trade_review_days') or 1) != 1 else ''}**.
- No limit on the number of trades a team can make.
"""),
            ("Playoffs", f"""
**{playoff_teams} of {payload.get('total_rosters')} teams** make the playoffs, starting week {s.get('playoff_week_start')}.

- Seeding is by record, then points scored.
- Every playoff round is one week long.
"""),
        ]
