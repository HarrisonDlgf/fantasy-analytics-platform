"""Privacy checks for the demo leagues and for the tool that makes them.

These are allowlist tests: rather than searching for real names (which would
mean writing the real names into a public file), they assert that every name in
a demo league comes from `make_demo`'s fictional pools.
"""

import json
import re
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase

from . import league_config
from .management.commands.make_demo import DIVISIONS, FIRST_NAMES, LAST_NAMES, TEAM_NAMES

DEMO_SLUGS = [s for s in league_config.available() if league_config.load(s).get("demo")]
GENERIC_DIVISIONS = {name for names in DIVISIONS.values() for name in names}


class DemoLeagueAllowlistTests(SimpleTestCase):
    def test_there_are_demo_leagues(self):
        self.assertTrue(DEMO_SLUGS, "No config is marked demo: true.")

    def test_every_name_comes_from_the_pools(self):
        for slug in DEMO_SLUGS:
            cfg = league_config.load(slug)
            data = json.loads(league_config.history_path(cfg).read_text())
            with self.subTest(slug=slug):
                self.assertEqual(data["external_id"], "0")
                self.assertEqual(cfg["external_id"], "0")
                self.assertEqual(cfg["identity"]["name_overrides"], {})
                for season in data["seasons"]:
                    self.assertEqual(season["league_name"], cfg["name"])
                    self.assertLessEqual(set(season["divisions"].values()), GENERIC_DIVISIONS)
                    for team in season["teams"]:
                        self.assertTrue(
                            team["name"] in TEAM_NAMES or re.fullmatch(r"Team \d+", team["name"]),
                            f"{season['year']}: unexpected team name",
                        )
                        self.assertEqual(team["logo_url"], "")
                        for owner in team["owners"]:
                            if not owner["uid"]:
                                continue
                            self.assertIn(owner["first_name"], FIRST_NAMES)
                            self.assertIn(owner["last_name"], LAST_NAMES)
                            self.assertRegex(owner["display_name"], r"^[a-z]+\d{2}$")

    def test_config_people_come_from_the_pools(self):
        for slug in DEMO_SLUGS:
            cfg = league_config.load(slug)
            for a, b in (cfg.get("rivalry") or {}).get("pairs", []):
                for name in (a, b):
                    first, last = name.split(" ", 1)
                    self.assertIn(first, FIRST_NAMES)
                    self.assertIn(last, LAST_NAMES)
            self.assertNotIn("formerly", cfg)


class MakeDemoTests(SimpleTestCase):
    """Run the anonymizer on a tiny league made of obviously real-looking names."""

    REAL = ["Margaret Okafor", "Okafor's Offense", "{11111111-2222-3333-4444-555555555555}",
            "mokafor", "Dennis Whitcombe", "Denny's Dynasty", "dwhit", "PS4 Division", "99887766"]

    def _league(self):
        def owner(uid, handle, first, last):
            return {"uid": uid, "display_name": handle, "first_name": first, "last_name": last}

        def season(year, okafor_uid):
            return {
                "year": year, "final_roster_week": None, "roster_weeks": [], "league_name": "Real Name League",
                "team_count": 2, "reg_season_weeks": 1, "playoff_team_count": 2,
                "divisions": {"0": "PS4 Division"}, "draft_type": "", "draft_rounds": 0, "draft": [],
                "matchups": [{"week": 1, "home_team_id": 1, "away_team_id": 2, "home_score": 100.0,
                              "away_score": 90.0, "is_playoff": False}],
                "teams": [
                    {"team_id": 1, "name": "Okafor's Offense", "abbrev": "OKA", "logo_url": "https://x/y.png",
                     "wins": 1, "losses": 0, "ties": 0, "points_for": 100.0, "points_against": 90.0,
                     "regular_standing": 1, "final_standing": 1, "division_id": 0, "division_name": "PS4 Division",
                     "owners": [owner(okafor_uid, "mokafor", "Margaret", "Okafor")], "rosters": {}},
                    {"team_id": 2, "name": "Denny's Dynasty", "abbrev": "DEN", "logo_url": "",
                     "wins": 0, "losses": 1, "ties": 0, "points_for": 90.0, "points_against": 100.0,
                     "regular_standing": 2, "final_standing": 2, "division_id": 0, "division_name": "PS4 Division",
                     "owners": [owner("{AAAAAAAA-0000-0000-0000-000000000002}", "dwhit", "Dennis", "Whitcombe")],
                     "rosters": {}},
                ],
            }

        history = {"slug": "real", "name": "Real Name League", "provider": "espn", "external_id": "99887766",
                   # The same person on a new account in 2021: must stay one person.
                   "seasons": [season(2020, "{11111111-2222-3333-4444-555555555555}"),
                               season(2021, "{11111111-2222-3333-4444-666666666666}")]}
        config = {"slug": "real", "name": "Real Name League", "provider": "espn", "external_id": "99887766",
                  "first_season": 2020, "last_season": 2021, "formerly": "Old Real Name League",
                  "identity": {"merge_groups": [], "name_overrides": {}},
                  "rivalry": {"week": 1, "from_season": 2020, "pairs": [["Margaret Okafor", "Dennis Whitcombe"]]}}
        return history, config

    def test_output_contains_no_input_identity(self):
        history, config = self._league()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "leagues" / "config").mkdir(parents=True)
            (root / "in.json").write_text(json.dumps(history))
            (root / "cfg.json").write_text(json.dumps(config))
            call_command("make_demo", source=str(root / "in.json"), config=str(root / "cfg.json"),
                         slug="demo", name="Demo League", short="DL", out=str(root), stdout=StringIO())
            out_text = (root / "data" / "demo" / "league_history.json").read_text()
            cfg_text = (root / "leagues" / "config" / "demo.json").read_text()
            for secret in self.REAL + ["Real Name League", "Old Real Name League", "Margaret", "Whitcombe"]:
                self.assertNotIn(secret, out_text)
                self.assertNotIn(secret, cfg_text)

            out = json.loads(out_text)
            names = {(s["year"], o["first_name"] + " " + o["last_name"])
                     for s in out["seasons"] for t in s["teams"] if t["team_id"] == 1 for o in t["owners"]}
            self.assertEqual(len({n for _, n in names}), 1, "One person on two accounts must keep one name.")
            cfg = json.loads(cfg_text)
            self.assertEqual(len(cfg["identity"]["merge_groups"]), 1)
            pair = cfg["rivalry"]["pairs"][0]
            self.assertEqual(pair[0], next(iter(names))[1])
