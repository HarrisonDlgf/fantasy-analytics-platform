"""Who is drafting around you, and what each of them actually does.

    python manage.py manager_intel --fetch-order
    python manage.py manager_intel --me "Jordan Vale"
    python manage.py manager_intel --me "Jordan Vale" --since 2021

A draft board is not twelve average managers, it is twelve specific people with
habits, sitting in a known order. This command joins those two facts: it reads
every past draft in the league to build a per-manager profile, pulls this
season's published pick order from the platform, and reports what the people
between your picks are likely to take before you pick again.

The forecast models each manager's *round* of first need at a position, not
their overall pick, because a round is comparable across seats while an overall
pick is not. That round distribution is then mapped through this year's seat to
a real overall pick. So "Sam Vale takes a QB in round 4" becomes "pick 46" only
after we know he is sitting at slot 3 this year.

The pick order is fetched by this command and cached to
data/<slug>/draft_order_<year>.json. Nothing in the web layer ever calls out.
"""

from __future__ import annotations

import json
import os
import statistics as st
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings as dj_settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config
from ...models import DraftPick, Season, TeamSeason

SKILL = ("QB", "RB", "WR", "TE")
ENDPOINT = (
    "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{year}"
    "/segments/0/leagues/{lid}?view=mDraftDetail&view=mSettings&view=mTeam"
)


def seat_pick(seat: int, rnd: int, teams: int) -> int:
    """Overall pick number for a seat in a snake draft."""
    within = seat if rnd % 2 else teams + 1 - seat
    return (rnd - 1) * teams + within


def seat_of(pick, teams: int) -> int:
    """Which seat made this pick. `slot` is position within the round."""
    return pick.slot if pick.round_num % 2 else teams + 1 - pick.slot


class Command(BaseCommand):
    help = "Per-manager draft tendencies mapped onto this year's pick order."

    def add_arguments(self, parser):
        parser.add_argument("--league", default="", help="League slug (default: ACTIVE_LEAGUE).")
        parser.add_argument("--me", default="", help="Your Owner.name; defaults to the config owner.")
        parser.add_argument("--year", type=int, default=0, help="Draft year (default: current season).")
        parser.add_argument("--since", type=int, default=2021, help="First season of the 'recent era'.")
        parser.add_argument("--fetch-order", action="store_true", help="Re-pull pick order from ESPN.")

    # ---------------------------------------------------------------- order
    def pick_order(self, cfg, year, refetch):
        cache = Path(dj_settings.BASE_DIR) / "data" / cfg["slug"] / f"draft_order_{year}.json"
        if cache.exists() and not refetch:
            return json.loads(cache.read_text())
        if cfg.get("provider") != "espn":
            raise CommandError("Only the ESPN provider can fetch a pick order.")
        s2, swid = os.getenv("ESPN_S2"), os.getenv("ESPN_SWID")
        if not (s2 and swid):
            raise CommandError("ESPN_S2 / ESPN_SWID are not set; cannot fetch the order.")
        url = ENDPOINT.format(year=year, lid=cfg["external_id"])
        req = urllib.request.Request(
            url, headers={"Cookie": f"espn_s2={s2}; SWID={swid}", "User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as fh:
            blob = json.load(fh)
        order = ((blob.get("settings") or {}).get("draftSettings") or {}).get("pickOrder")
        if not order:
            raise CommandError(f"{cfg['slug']} {year}: the platform has not published a pick order yet.")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"year": year, "pickOrder": order}, indent=2))
        self.stdout.write(self.style.SUCCESS(f"cached pick order -> {cache}"))
        return {"year": year, "pickOrder": order}

    # -------------------------------------------------------------- profile
    def profiles(self, seasons, since):
        """first-need round distribution + positional mix, per owner."""
        prof = defaultdict(lambda: {
            "first": defaultdict(list), "mix": defaultdict(Counter), "n": 0, "years": []
        })
        for s in seasons:
            teams = s.team_count or 12
            by_team = defaultdict(list)
            for p in DraftPick.objects.filter(season=s).select_related("team_season__owner"):
                if p.team_season and p.team_season.owner:
                    by_team[p.team_season.owner.name].append(p)
            for name, picks in by_team.items():
                if s.year < since:
                    continue
                rec = prof[name]
                rec["n"] += 1
                rec["years"].append(s.year)
                picks.sort(key=lambda p: p.overall)
                seen = set()
                for p in picks:
                    pos = p.position or "?"
                    bucket = "1-3" if p.round_num <= 3 else "4-7" if p.round_num <= 7 else "8-11" if p.round_num <= 11 else "12+"
                    rec["mix"][bucket][pos] += 1
                    if pos not in seen:
                        seen.add(pos)
                        rec["first"][pos].append(p.round_num)
        return prof

    def handle(self, *args, **opts):
        cfg = league_config.load(opts["league"] or dj_settings.ACTIVE_LEAGUE)
        seasons = sorted(Season.objects.exclude(draft_picks=None), key=lambda s: s.year)
        if not seasons:
            raise CommandError("No drafts ingested. Run refresh_league then seed_from_json.")
        year = opts["year"] or (max(s.year for s in seasons) + 1)
        cur = Season.objects.filter(year=year).first()
        teams = (cur.team_count if cur else 0) or 12
        since = opts["since"]

        order = self.pick_order(cfg, year, opts["fetch_order"])["pickOrder"]
        seat_by_owner, owner_by_seat = {}, {}
        for i, tid in enumerate(order, 1):
            ts = TeamSeason.objects.filter(season=cur, external_team_id=tid).select_related("owner").first()
            nm = ts.owner.name if (ts and ts.owner) else f"team {tid}"
            owner_by_seat[i] = nm
            seat_by_owner[nm] = i

        me = opts["me"] or cfg.get("owner_name") or ""
        if me not in seat_by_owner:
            matches = [n for n in seat_by_owner if me.lower() in n.lower()] if me else []
            if len(matches) != 1:
                raise CommandError(
                    f"Pass --me with one of: {', '.join(sorted(seat_by_owner))}"
                )
            me = matches[0]
        my_seat = seat_by_owner[me]

        hist = [s for s in seasons if s.year >= since]
        prof = self.profiles(hist, since)
        rounds = max((s.draft_rounds or 0) for s in seasons) or 16
        my_picks = [seat_pick(my_seat, r, teams) for r in range(1, rounds + 1)]

        w = self.stdout.write
        w("")
        w(f"{cfg['name']} {year} draft -- {me} picks from seat {my_seat} of {teams}")
        w(f"profiles built from {len(hist)} season(s): {', '.join(str(s.year) for s in hist)}")
        if len(hist) < 4:
            w(self.style.WARNING(f"  thin history ({len(hist)} drafts) -- treat every tendency below as weak"))
        w(f"my picks: {', '.join('#' + str(p) for p in my_picks[:8])} ...")

        # ---- the order
        w("")
        w("=" * 96)
        w("THIS YEAR'S SEATS")
        w(f"  {'seat':<6}{'manager':<24}{'first QB rd':>12}{'first TE rd':>12}{'drafts':>8}   opening 3 rounds")
        for seat in range(1, teams + 1):
            nm = owner_by_seat[seat]
            p = prof.get(nm)
            if not p or not p["n"]:
                w(f"  {seat:<6}{nm:<24}{'-':>12}{'-':>12}{0:>8}   (no history)")
                continue
            q = p["first"].get("QB") or []
            t = p["first"].get("TE") or []
            top = p["mix"]["1-3"].most_common(3)
            shape = " ".join(f"{k}x{v}" for k, v in top)
            mark = "  <-- YOU" if seat == my_seat else ""
            w(f"  {seat:<6}{nm:<24}"
              f"{(f'{st.median(q):.0f}' if q else '-'):>12}"
              f"{(f'{st.median(t):.0f}' if t else '-'):>12}"
              f"{p['n']:>8}   {shape}{mark}")

        # ---- who is between my picks
        w("")
        w("=" * 96)
        w("WHO PICKS BETWEEN MY PICKS (and what they are due to take)")
        for i in range(min(6, len(my_picks) - 1)):
            a, b = my_picks[i], my_picks[i + 1]
            gap = list(range(a + 1, b))
            if not gap:
                continue
            w("")
            w(f"  after my #{a} -> before my #{b}   ({len(gap)} picks)")
            names = []
            for pk in gap:
                rnd = (pk - 1) // teams + 1
                within = (pk - 1) % teams + 1
                seat = within if rnd % 2 else teams + 1 - within
                names.append((pk, owner_by_seat[seat], rnd))
            for pos in SKILL:
                exp, due = 0.0, []
                for pk, nm, rnd in names:
                    p = prof.get(nm)
                    if not p or not p["first"].get(pos):
                        continue
                    rr = p["first"][pos]
                    share = sum(1 for x in rr if x == rnd) / len(rr)
                    exp += share
                    if share >= 0.4:
                        due.append(f"{nm.split()[0]}@{pk}")
                lbl = f"expected {pos}s taken"
                w(f"    {lbl:<24}{exp:>5.1f}" + (f"   likely: {', '.join(due)}" if due else ""))
            counts = Counter(nm for _, nm, _ in names)
            w(f"    managers picking:       " + ", ".join(f"{n.split()[0]}x{c}" for n, c in counts.most_common()))

        # ---- position-gone forecast at each of my picks
        w("")
        w("=" * 96)
        w("FORECAST: how many are off the board when I pick")
        w("  expected count of managers who have taken their FIRST at each position")
        w(f"  {'my pick':<10}{'round':>6}" + "".join(f"{p+'s':>8}" for p in SKILL))
        for r, pk in enumerate(my_picks[:8], 1):
            line = {}
            for pos in SKILL:
                exp = 0.0
                for seat in range(1, teams + 1):
                    if seat == my_seat:
                        continue
                    nm = owner_by_seat[seat]
                    p = prof.get(nm)
                    if not p or not p["first"].get(pos):
                        continue
                    rr = p["first"][pos]
                    exp += sum(1 for x in rr if seat_pick(seat, x, teams) < pk) / len(rr)
                line[pos] = exp
            w(f"  #{pk:<9}{r:>6}" + "".join(f"{line[p]:>8.1f}" for p in SKILL))
        w("")
