"""The data-driven recap writer: right facts, safe Markdown, never clobbers edits."""

from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from . import stats
from .management.commands.write_recaps import a, esc, ordinal
from .models import League, Matchup, Owner, Recap, Season, TeamSeason
from .templatetags.league_extras import render_markdown


class HelperTests(TestCase):
    def test_markdown_special_characters_are_escaped(self):
        self.assertEqual(esc("*Best* [team](x)"), r"\*Best\* \[team\]\(x\)")
        self.assertNotIn("<em>", render_markdown(esc("*Best*")))
        self.assertNotIn("<a", render_markdown(esc("[click](https://example.com)")))

    def test_articles_and_ordinals(self):
        self.assertEqual([a(w) for w in ("11–2", "9–5", "8–6", "80%", "12%")],
                         ["an 11–2", "a 9–5", "an 8–6", "an 80%", "a 12%"])
        self.assertEqual([ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"])


class WriteRecapsTests(TestCase):
    """Four teams, three regular-season weeks, a two-team final."""

    @classmethod
    def setUpTestData(cls):
        stats.clear_caches()
        league = League.objects.create(slug=settings.ACTIVE_LEAGUE, name="Test League",
                                       external_id="0", first_season=2021, last_season=2021)
        season = Season.objects.create(league=league, year=2021, team_count=4, reg_season_weeks=3,
                                       playoff_team_count=2, is_complete=True)
        people = [("{A}", "Avery Ashby", "*Bold* Name"), ("{B}", "Blair Brook", "Second"),
                  ("{C}", "Casey Cole", "Third"), ("{D}", "Drew Dale", "Fourth")]
        cls.teams = []
        for i, (uid, real, team) in enumerate(people, start=1):
            owner = Owner.objects.create(league=league, uid=uid, display_name=uid, real_name=real)
            cls.teams.append(TeamSeason.objects.create(
                season=season, owner=owner, external_team_id=i, team_name=team,
                regular_standing=i, final_standing=i))
        A, B, C, D = cls.teams
        games = [(1, A, B, 120, 100), (1, C, D, 90, 80), (2, A, C, 110, 95), (2, B, D, 105, 70),
                 (3, A, D, 130, 60), (3, B, C, 101, 100.5)]
        for week, home, away, hs, as_ in games:
            Matchup.objects.create(season=season, week=week, home=home, away=away,
                                   home_score=hs, away_score=as_)
        Matchup.objects.create(season=season, week=4, home=A, away=B, home_score=140, away_score=99,
                               is_playoff=True)
        for t in cls.teams:
            wins = losses = pf = pa = 0
            for m in Matchup.objects.filter(season=season, is_playoff=False):
                for me, opp, ms, os_ in ((m.home, m.away, m.home_score, m.away_score),
                                         (m.away, m.home, m.away_score, m.home_score)):
                    if me.pk == t.pk:
                        wins += ms > os_
                        losses += ms < os_
                        pf += ms
                        pa += os_
            TeamSeason.objects.filter(pk=t.pk).update(wins=wins, losses=losses,
                                                      points_for=pf, points_against=pa)
        cls.season = season

    def run_command(self, *args):
        call_command("write_recaps", *args, stdout=StringIO())

    def test_season_recap_names_the_champion_and_final(self):
        self.run_command()
        recap = Recap.objects.get(season=self.season, owner=None)
        self.assertEqual(recap.headline, "Avery Ashby wins the 2021 title")
        self.assertIn("**Avery Ashby** (\\*Bold\\* Name)", recap.body_markdown)
        self.assertIn("after a 3–0 regular season as the 1st seed", recap.body_markdown)
        self.assertIn("beating **Blair Brook** 140.0–99.0 in the final", recap.body_markdown)
        self.assertIn("Drew Dale finished last in the regular season at 0–3", recap.body_markdown)
        self.assertIn("closest game: Blair Brook over Casey Cole by 0.5 in week 3", recap.body_markdown)
        self.assertFalse(recap.is_ai_generated)
        html = render_markdown(recap.body_markdown)
        self.assertIn("*Bold* Name", html)  # escaped, so it renders literally rather than as <em>

    def test_every_manager_gets_a_team_recap(self):
        self.run_command()
        self.assertEqual(Recap.objects.filter(season=self.season, owner__isnull=False).count(), 4)
        last = Recap.objects.get(season=self.season, owner=self.teams[3].owner)
        self.assertEqual(last.headline, "4th seed · finished 4th")
        self.assertIn("went 0–3", last.body_markdown)
        self.assertIn("They missed the playoffs.", last.body_markdown)

    def test_existing_recaps_are_left_alone_unless_overwrite(self):
        Recap.objects.create(season=self.season, owner=None, headline="Hand-written",
                             body_markdown="Kept.")
        self.run_command()
        self.assertEqual(Recap.objects.get(season=self.season, owner=None).headline, "Hand-written")
        self.run_command("--overwrite")
        self.assertEqual(Recap.objects.get(season=self.season, owner=None).headline,
                         "Avery Ashby wins the 2021 title")

    def test_running_twice_does_not_duplicate(self):
        self.run_command()
        self.run_command()
        self.assertEqual(Recap.objects.filter(season=self.season).count(), 5)
