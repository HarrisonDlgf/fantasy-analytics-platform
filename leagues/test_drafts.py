"""The Drafts page on a small league: three drafts, weekly rosters, known answers."""

from django.conf import settings
from django.test import Client, TestCase

from . import stats
from .models import DraftPick, League, Owner, RosterSpot, Season, TeamSeason


class DraftReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        stats.clear_caches()
        cls.league = League.objects.create(slug=settings.ACTIVE_LEAGUE, name="Test League",
                                           external_id="0", first_season=2022, last_season=2024)
        a = Owner.objects.create(league=cls.league, uid="{A}", display_name="a", real_name="Avery Ashby")
        b = Owner.objects.create(league=cls.league, uid="{B}", display_name="b", real_name="Blair Brook")
        for year in (2022, 2023, 2024):
            season = Season.objects.create(league=cls.league, year=year, team_count=2, reg_season_weeks=2,
                                           playoff_team_count=1, draft_type="snake", draft_rounds=10)
            ta = TeamSeason.objects.create(season=season, owner=a, external_team_id=1, team_name="A",
                                           wins=2, regular_standing=1, final_standing=1)
            tb = TeamSeason.objects.create(season=season, owner=b, external_team_id=2, team_name="B",
                                           losses=2, regular_standing=2, final_standing=2)
            # Avery picks first every year and drafts the better player.
            picks = [(ta, "Star Back", "RB", 1), (tb, "Dud Back", "RB", 2)]
            picks += [(t, f"Filler {year}-{n}", "WR", n) for n, t in
                      enumerate([tb, ta] * 9, start=3)]
            for team, name, pos, overall in picks:
                DraftPick.objects.create(season=season, team_season=team, overall=overall,
                                         round_num=(overall + 1) // 2, slot=2 - overall % 2,
                                         player_name=name, position=pos)
            # Weekly rosters change between weeks, so the season counts for value.
            RosterSpot.objects.create(team_season=ta, week=1, slot="RB", position="RB",
                                      player_name="Star Back", points=30)
            RosterSpot.objects.create(team_season=ta, week=2, slot="RB", position="RB",
                                      player_name="Star Back", points=25)
            RosterSpot.objects.create(team_season=tb, week=1, slot="RB", position="RB",
                                      player_name="Dud Back", points=4)
            RosterSpot.objects.create(team_season=tb, week=2, slot="WR", position="WR",
                                      player_name=f"Filler {year}-3", points=9)

    def test_review_numbers(self):
        review = stats.draft_review(self.league.pk)
        self.assertEqual(review["slot_years"], [2022, 2023, 2024])
        self.assertEqual(review["slots"]["slots"][0]["titles"], 3)   # slot 1 won every year
        self.assertLess(review["slots"]["r"], 0)
        self.assertEqual(review["value_years"], [2022, 2023, 2024])
        self.assertEqual(review["outcome"]["best_made"], 3)
        # An early pick nobody rostered is a worse bust than one who finished where he went.
        self.assertEqual(review["busts"][0]["finish"], "never rostered")
        self.assertNotIn("Star Back", [b["player"] for b in review["busts"]])
        self.assertEqual(review["managers"][0]["owner"].name, "Avery Ashby")

    def test_page_renders_every_section(self):
        html = Client().get("/drafts/").content.decode()
        for heading in ("Does draft position matter?", "What each round returns",
                        "Steals and busts", "Does the best draft win?"):
            self.assertIn(heading, html)
        self.assertIn("Star Back", html)
