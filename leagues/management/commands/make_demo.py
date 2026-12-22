"""Turn a real league's history into a publishable demo league.

    python manage.py make_demo --source data/<real>/league_history.json \\
        --config leagues/config/<real>.json --slug ridgeline \\
        --name "Ridgeline Football League" --short RFL

Everything that identifies a person is replaced; everything that makes the site
worth looking at is kept. Concretely:

- **Replaced:** real names, platform handles, platform uids, team names and
  abbreviations, division names, the league's name and platform id, and the
  rivalry pairs in the config (rewritten to the new names).
- **Dropped:** team logos and avatars (often photos), and anything narrative --
  bios, taglines, recaps -- because those are written *about* real people.
- **Kept:** scores, records, schedules, rosters and drafts. NFL players are
  public figures; the numbers are what the models run on.

Identity structure survives the swap. The real config is resolved first, so a
person who held three accounts becomes one fake person holding three fake
accounts, merged by an explicit `merge_groups` entry. Co-owners stay co-owners,
orphaned rosters stay orphaned.

The mapping is a seeded shuffle over a fixed name pool, so a re-run produces the
same demo league. It is never written anywhere: the output contains only the
fake side, and the order people are drawn in depends on the real data, which
this repo does not include.

Check the result with the allowlist test (`leagues/test_demo_privacy.py`), which
fails if any name on a built page is not from the pools below.
"""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from ...identity import Resolver

FIRST_NAMES = [
    "Avery", "Blake", "Cameron", "Dakota", "Elliot", "Finley", "Gray", "Harper",
    "Indigo", "Jules", "Kendall", "Logan", "Morgan", "Noel", "Oakley", "Parker",
    "Quinn", "Reese", "Sawyer", "Tatum", "Umar", "Vaughn", "Wren", "Xavi",
    "Yusuf", "Zion", "Arlo", "Beck", "Callum", "Dorian", "Emeka", "Felix",
    "Gideon", "Hollis", "Ignacio", "Jasper", "Kofi", "Leon", "Matteo", "Niko",
    "Otis", "Pablo", "Rafael", "Soren", "Tobias", "Ulysses", "Viktor", "Wesley",
    "Yannick", "Zane", "Anders", "Bastian", "Cyrus", "Desmond", "Ezra", "Florian",
    "Gustavo", "Henrik", "Idris", "Joaquin",
]
LAST_NAMES = [
    "Abernathy", "Bellweather", "Castellanos", "Delacroix", "Eastwick", "Fairbanks",
    "Galloway", "Hargrove", "Ingleby", "Jessup", "Kingsley", "Lockhart", "Merriweather",
    "Northcott", "Okonkwo", "Pemberton", "Quintero", "Rutherford", "Sandoval", "Thackeray",
    "Underhill", "Valderrama", "Whitlock", "Yardley", "Zamora", "Ashby", "Blackwood",
    "Carrington", "Dunmore", "Ellsworth", "Fenwick", "Greenhalgh", "Holloway", "Ivers",
    "Jankowski", "Kowalczyk", "Lindqvist", "Marchetti", "Nakamura", "Oyelaran", "Petrakis",
    "Ravensworth", "Szymanski", "Takahashi", "Uribe", "Vasquez-Lowe", "Wexley", "Yamamoto",
    "Zielinski", "Achterberg", "Brightwater", "Cordova", "Drummond", "Esposito", "Forsythe",
    "Gutierrez-Hale", "Halvorsen", "Iwasaki", "Jovanovic", "Kensington",
]
TEAM_NAMES = [
    "Ridge Runners", "Fourth & Long", "Blitz Brigade", "Red Zone Raiders", "Gridiron Ghosts",
    "Hail Mary Heroes", "Sunday Scaries", "Waiver Wire Warriors", "Bench Mob", "Pick Six Posse",
    "Two-Point Tries", "Goal Line Stand", "Audible Alert", "Play Action", "Shotgun Formation",
    "Nickel Package", "Prevent Defense", "Onside Kicks", "Fair Catch Club", "Coffin Corner",
    "Hurry-Up Offense", "Flea Flickers", "Hook and Ladder", "Wildcat Wanderers", "Spread Offense",
    "Air Raid", "Ground and Pound", "Trench Warfare", "Clock Killers", "Garbage Time Heroes",
    "Hard Count", "Victory Formation", "Muffed Punts", "Pylon Cams", "Chain Gang",
    "Moving the Sticks", "Third & Short", "False Starts", "Delay of Game", "Touchback Kings",
    "Squib Kicks", "Bootleg Bandits", "Draw Play Dynasty", "Screen Pass Society", "Zone Blitz",
    "Cover Two", "Man Coverage", "Slot Machines", "Deep Threats", "Check Downs",
    "Pocket Presence", "Scramble Drill", "Overtime Ops", "Lateral Thinking", "Sideline Sprinters",
    "Late Hits", "Neutral Zone", "Tight Window", "Ball Hawks", "Field Goal Unit",
]
DIVISIONS = {
    1: ["League"],
    2: ["East", "West"],
    3: ["East", "Central", "West"],
    4: ["North", "South", "East", "West"],
}


def abbrev(team_name: str) -> str:
    words = [w for w in team_name.replace("&", " ").replace("-", " ").split() if w[0].isalnum()]
    letters = "".join(w[0] for w in words).upper()
    return (letters if len(letters) >= 2 else team_name[:3].upper())[:4]


class Command(BaseCommand):
    help = "Write a pseudonymized copy of a league (history JSON + config) for public demos."

    def add_arguments(self, parser):
        parser.add_argument("--source", required=True, help="Real league_history.json.")
        parser.add_argument("--config", required=True, help="Real league config JSON.")
        parser.add_argument("--slug", required=True)
        parser.add_argument("--name", required=True, help="Demo league name.")
        parser.add_argument("--short", required=True, help="Demo short name.")
        parser.add_argument("--tagline", default="")
        parser.add_argument("--rules-db", default="", help="Optional SQLite file to copy the rulebook from.")
        parser.add_argument("--seed", type=int, default=2026)
        parser.add_argument("--out", default=".", help="Repo root to write data/ and leagues/config/ under.")

    def handle(self, *args, **o):
        src = json.loads(Path(o["source"]).read_text())
        real_cfg = json.loads(Path(o["config"]).read_text())
        if len(FIRST_NAMES) < 30 or len(TEAM_NAMES) < 30:
            raise CommandError("Name pools are too small.")

        people, uid_to_key = Resolver(real_cfg).resolve(src["seasons"])
        rng = random.Random(o["seed"])
        firsts, lasts, teams = FIRST_NAMES[:], LAST_NAMES[:], TEAM_NAMES[:]
        rng.shuffle(firsts), rng.shuffle(lasts), rng.shuffle(teams)
        if len(people) > min(len(firsts), len(lasts), len(teams)):
            raise CommandError(f"{len(people)} people but the pools only cover {len(teams)}.")

        espn = src.get("provider", real_cfg.get("provider")) == "espn"
        order = sorted(people.values(), key=lambda p: (min(p.primary_years | p.co_years or {9999}), p.key))
        fake_person: dict[str, dict] = {}
        fake_uid: dict[str, str] = {}
        for i, person in enumerate(order):
            first, last = firsts[i], lasts[i]
            fake_person[person.key] = {
                "first": first,
                "last": last,
                "name": f"{first} {last}",
                "handle": f"{first[0].lower()}{last.lower().replace('-', '')}{rng.randint(1, 99):02d}",
                "team": teams[i],
            }
            for uid in sorted(person.uids):
                fake_uid[uid] = self._uid(rng, espn)

        def owner_record(owner: dict) -> dict:
            uid = owner.get("uid") or ""
            if not uid or uid not in uid_to_key:
                return {"uid": "", "display_name": "", "first_name": "", "last_name": ""}
            fp = fake_person[uid_to_key[uid]]
            return {"uid": fake_uid[uid], "display_name": fp["handle"],
                    "first_name": fp["first"], "last_name": fp["last"]}

        out = {"slug": o["slug"], "name": o["name"], "provider": src.get("provider"),
               "external_id": "0", "seasons": []}
        for season in src["seasons"]:
            s = dict(season)
            s["league_name"] = o["name"]
            div_ids = sorted((season.get("divisions") or {}).keys(), key=lambda k: int(k))
            names = DIVISIONS.get(len(div_ids)) or [f"Division {i + 1}" for i in range(len(div_ids))]
            div_map = {k: names[i] for i, k in enumerate(div_ids)}
            s["divisions"] = {k: div_map[k] for k in div_ids}
            s["teams"] = []
            for team in season["teams"]:
                t = dict(team)
                owners = team.get("owners") or []
                primary = owners[0].get("uid") if owners else ""
                fp = fake_person.get(uid_to_key.get(primary, ""), None)
                t["name"] = fp["team"] if fp else f"Team {team['team_id']}"
                t["abbrev"] = abbrev(t["name"])
                t["logo_url"] = ""
                t["owners"] = [owner_record(x) for x in owners]
                key = str(team.get("division_id"))
                if key in div_map:
                    t["division_name"] = div_map[key]
                elif team.get("division_name"):
                    t["division_name"] = ""
                s["teams"].append(t)
            out["seasons"].append(s)

        cfg = self._config(real_cfg, o, people, uid_to_key, fake_person, fake_uid)
        root = Path(o["out"])
        data_dir = root / "data" / o["slug"]
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "league_history.json").write_text(json.dumps(out, indent=1))
        (root / "leagues" / "config" / f"{o['slug']}.json").write_text(json.dumps(cfg, indent=2) + "\n")
        if o["rules_db"]:
            rules = self._rules(o["rules_db"])
            (data_dir / "rules.json").write_text(json.dumps(rules, indent=1))
        self.stdout.write(self.style.SUCCESS(
            f"{o['slug']}: {len(people)} people, {len(out['seasons'])} seasons -> {data_dir}"))

    @staticmethod
    def _uid(rng: random.Random, espn: bool) -> str:
        if espn:
            h = "".join(rng.choice("0123456789ABCDEF") for _ in range(32))
            return "{%s-%s-%s-%s-%s}" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])
        return str(rng.randint(10**17, 10**18 - 1))

    def _config(self, real, o, people, uid_to_key, fake_person, fake_uid) -> dict:
        ident = real.get("identity") or {}

        def by_real_name(name):
            for p in people.values():
                if p.name == name:
                    return fake_person[p.key]["name"]
            raise CommandError("A rivalry pair names someone who isn't in the data.")

        cfg = {
            "slug": o["slug"],
            "name": o["name"],
            "short_name": o["short"],
            "tagline": o["tagline"],
            "provider": real["provider"],
            "external_id": "0",
            "first_season": real["first_season"],
            "last_season": real["last_season"],
            "current_season": real.get("current_season", real["last_season"]),
            "former_names": {},
            "theme": {k: v for k, v in (real.get("theme") or {}).items() if not k.startswith("_")},
            "identity": {
                "_comment": "Demo league: every person, handle and uid here is fictional.",
                "merge_groups": [
                    sorted(fake_uid[u] for u in p.uids) for p in people.values() if len(p.uids) > 1
                ],
                "never_merge": [],
                "name_overrides": {},
                "exclude_uids": sorted(fake_uid[u] for u in ident.get("exclude_uids") or [] if u in fake_uid),
                "roster_owners": {
                    k: fake_uid[v] for k, v in (ident.get("roster_owners") or {}).items()
                    if not k.startswith("_") and v in fake_uid
                },
            },
            "site_title": f"{o['name']} (demo)",
            "share_description": f"{o['name']}: a demo league with every manager renamed.",
            "site_url": "",
            "demo": True,
        }
        for key in ("roster_weeks", "place_non_playoff_by_regular_season", "rulebook_label"):
            if key in real:
                cfg[key] = real[key]
        if isinstance(real.get("non_playoff_tiebreak"), dict):
            cfg["non_playoff_tiebreak"] = {k: v for k, v in real["non_playoff_tiebreak"].items() if not k.startswith("_")}
        elif real.get("non_playoff_tiebreak"):
            cfg["non_playoff_tiebreak"] = real["non_playoff_tiebreak"]
        rules = {k: v for k, v in (real.get("rules") or {}).items() if not k.startswith("_")}
        if rules:
            cfg["rules"] = rules
        riv = real.get("rivalry") or {}
        if riv.get("pairs"):
            cfg["rivalry"] = {
                "week": riv.get("week"),
                "from_season": riv.get("from_season"),
                "pairs": [[by_real_name(a), by_real_name(b)] for a, b in riv["pairs"]],
            }
        return cfg

    @staticmethod
    def _rules(db_path: str) -> list[dict]:
        con = sqlite3.connect(db_path)
        rows = con.execute(
            "select title, body_markdown, sort_order from leagues_rulesection order by sort_order, id"
        ).fetchall()
        return [{"title": t, "body_markdown": b, "sort_order": n} for t, b, n in rows]
