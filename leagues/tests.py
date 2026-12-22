"""Tests that matter: no secret reaches a page, and no page reaches the API."""

from __future__ import annotations

import os

from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import stats
from .identity import Resolver, title_case_name
from .models import League, Owner, Season, TeamSeason

SECRET_MARKERS = ("sk-ant-", "ANTHROPIC_API_KEY", "ESPN_S2", "espn_s2")

# The manifest storage needs a collectstatic run; tests only care about markup.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class SecretLeakTests(TestCase):
    """Walk every public page and assert nothing secret is in the response."""

    @classmethod
    def setUpTestData(cls):
        stats.clear_caches()
        cls.league = League.objects.create(
            slug="ridgeline",
            name="Test League",
            external_id="1",
            first_season=2020,
            last_season=2021,
            current_season=2022,
        )
        owner = Owner.objects.create(
            league=cls.league, uid="{A}", display_name="handle", real_name="Test Person"
        )
        season = Season.objects.create(
            league=cls.league, year=2021, team_count=2, reg_season_weeks=13,
            playoff_team_count=2, is_complete=True, champion=owner,
        )
        TeamSeason.objects.create(
            season=season, owner=owner, external_team_id=1, team_name="Team",
            wins=1, regular_standing=1, final_standing=1,
        )

    def _pages(self):
        return [
            reverse("leagues:home"),
            reverse("leagues:managers"),
            reverse("leagues:records"),
            reverse("leagues:standings"),
            reverse("leagues:seasons"),
            reverse("leagues:season_detail", args=[2021]),
            reverse("leagues:recaps"),
            reverse("leagues:rivalries"),
            reverse("leagues:rules"),
            reverse("leagues:models"),
            reverse("leagues:drafts"),
            reverse("leagues:season_odds", args=[2021]),
        ]

    @override_settings(ACTIVE_LEAGUE="ridgeline", STORAGES=PLAIN_STATIC)
    def test_no_secret_in_any_response(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-canary-value-do-not-leak"
        client = Client()
        for path in self._pages():
            with self.subTest(path=path):
                body = client.get(path).content.decode("utf-8", "replace")
                self.assertNotIn("sk-ant-", body)
                for marker in SECRET_MARKERS:
                    self.assertNotIn(marker, body)

    @override_settings(ACTIVE_LEAGUE="ridgeline", DEBUG=True, STORAGES=PLAIN_STATIC)
    def test_debug_error_page_does_not_expose_the_key(self):
        """Even a 500 with DEBUG on must not print the key."""
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-canary-value-do-not-leak"
        body = Client(raise_request_exception=False).get("/seasons/1899/").content.decode(
            "utf-8", "replace"
        )
        self.assertNotIn("sk-ant-", body)


class WebLayerIsolationTests(TestCase):
    def test_checks_pass(self):
        """The system checks include the no-API-client-in-views rule."""
        call_command("check")

    def test_views_do_not_import_network_clients(self):
        import inspect

        from . import stats, views

        for module in (views, stats):
            source = inspect.getsource(module)
            self.assertNotIn("import anthropic", source)
            self.assertNotIn("import espn_api", source)


class IdentityTests(TestCase):
    def test_title_case_leaves_initialisms_alone(self):
        self.assertEqual(title_case_name("sam vale"), "Sam Vale")
        self.assertEqual(title_case_name("TJ Moreno"), "TJ Moreno")
        self.assertEqual(title_case_name("Ruiz-garcia"), "Ruiz-Garcia")
        self.assertEqual(title_case_name("O'Neill"), "O'Neill")

    def test_same_name_different_accounts_merge_only_without_overlap(self):
        seasons = [
            {"year": 2020, "teams": [
                {"team_id": 1, "logo_url": "", "owners": [
                    {"uid": "{OLD}", "display_name": "old", "first_name": "Sam", "last_name": "Vale"}]},
                {"team_id": 2, "logo_url": "", "owners": [
                    {"uid": "{OTHER}", "display_name": "x", "first_name": "Sam", "last_name": "Vale"}]},
            ]},
            {"year": 2021, "teams": [
                {"team_id": 1, "logo_url": "", "owners": [
                    {"uid": "{NEW}", "display_name": "new", "first_name": "Sam", "last_name": "Vale"}]},
            ]},
        ]
        people, uid_to_key = Resolver({}).resolve(seasons)
        # {OLD} and {OTHER} both managed in 2020, so they stay separate people.
        self.assertNotEqual(uid_to_key["{OLD}"], uid_to_key["{OTHER}"])
        # {NEW} never overlaps {OLD}, so it folds in.
        self.assertEqual(uid_to_key["{OLD}"], uid_to_key["{NEW}"])

    def test_co_owner_only_account_is_not_a_manager(self):
        seasons = [
            {"year": 2020, "teams": [
                {"team_id": 1, "logo_url": "", "owners": [
                    {"uid": "{BOSS}", "display_name": "boss", "first_name": "A", "last_name": "B"},
                    {"uid": "{SIDEKICK}", "display_name": "side", "first_name": "C", "last_name": "D"},
                ]},
            ]},
        ]
        people, uid_to_key = Resolver({}).resolve(seasons)
        self.assertTrue(people[uid_to_key["{BOSS}"]].is_manager)
        self.assertFalse(people[uid_to_key["{SIDEKICK}"]].is_manager)
