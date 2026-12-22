"""Player positions: ESPN's position ids, the repair for old pulls, and pick backfill."""

from django.test import TestCase

from .ingest.espn import POSITION_IDS
from .management.commands.seed_from_json import Command as Seed, repair_positions
from .models import DraftPick, League, Owner, RosterSpot, Season, TeamSeason


def _season(*positions):
    return {"teams": [{"rosters": {"1": [{"position": p} for p in positions]}}]}


class PositionIdTests(TestCase):
    def test_player_position_ids_are_not_lineup_slots(self):
        self.assertEqual([POSITION_IDS[i] for i in (1, 2, 3, 4, 5, 16)],
                         ["QB", "RB", "WR", "TE", "K", "D/ST"])


class RepairTests(TestCase):
    def test_slot_labelled_season_is_translated_back(self):
        season = _season("TQB", "RB", "RB/WR", "WR", "WR/TE", "D/ST")
        self.assertEqual(repair_positions(season), 4)
        fixed = [p["position"] for p in season["teams"][0]["rosters"]["1"]]
        self.assertEqual(fixed, ["QB", "RB", "WR", "TE", "K", "D/ST"])

    def test_clean_season_is_left_alone(self):
        season = _season("QB", "RB", "WR", "TE", "K", "D/ST")
        self.assertEqual(repair_positions(season), 0)
        self.assertEqual(season["teams"][0]["rosters"]["1"][2]["position"], "WR")


class PickBackfillTests(TestCase):
    def test_pick_takes_position_from_the_nearest_season(self):
        league = League.objects.create(slug="t", name="T", external_id="0",
                                       first_season=2020, last_season=2022)
        owner = Owner.objects.create(league=league, uid="{A}", display_name="a")
        teams = {}
        for year, team_name in ((2020, "Old"), (2022, "New")):
            season = Season.objects.create(league=league, year=year, team_count=1)
            teams[year] = TeamSeason.objects.create(season=season, owner=owner,
                                                    external_team_id=1, team_name=team_name)
        RosterSpot.objects.create(team_season=teams[2020], week=1, slot="RB", position="RB",
                                  player_name="Two Way", pro_team="AAA")
        RosterSpot.objects.create(team_season=teams[2022], week=1, slot="WR", position="WR",
                                  player_name="Two Way", pro_team="BBB")
        season_2022 = teams[2022].season
        Seed._seed_draft(season_2022, {"draft": [
            {"team_id": 1, "overall": 1, "round_num": 1, "slot": 1, "player_name": "Two Way"},
            {"team_id": 1, "overall": 2, "round_num": 2, "slot": 1, "player_name": "Never Played"},
        ]}, {1: teams[2022]})
        picks = list(DraftPick.objects.filter(season=season_2022).order_by("overall"))
        self.assertEqual((picks[0].position, picks[0].pro_team), ("WR", "BBB"))
        self.assertEqual(picks[1].position, "")
