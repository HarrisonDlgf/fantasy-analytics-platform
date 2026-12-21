"""Regression tests for the security fixes: markup sanitizing, the web-layer
network guard, query validation, theme injection, and shipped headers."""

import json
import tempfile
from pathlib import Path

from html.parser import HTMLParser

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings

from . import checks
from .context_processors import SAFE_VALUE
from .models import League, Owner
from .templatetags.league_extras import render_markdown

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))


class MarkdownSanitizingTests(SimpleTestCase):
    ATTACKS = [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        '<a href="javascript:alert(1)">a</a>',
        "[x](javascript:alert(1))",
        "[x](JaVa\tScRiPt:alert(1))",
        "[x](javascript&#58;alert(1))",
        "[x](&#106;avascript:alert(1))",
        "[x](vbscript:msgbox(1))",
        "![i](data:text/html;base64,PHNjcmlwdD4=)",
        '# Heading {: onclick="alert(1)" }',
    ]

    def test_attacks_are_neutralized(self):
        """Parse the output like a browser would and inspect real tags and attributes.
        Escaped text such as `&lt;img onerror=...&gt;` is harmless and allowed."""
        for attack in self.ATTACKS:
            with self.subTest(attack=attack):
                parser = _TagCollector()
                parser.feed(render_markdown(attack))
                for tag, attrs in parser.tags:
                    self.assertNotIn(tag, {"script", "iframe", "object", "embed"})
                    for name, value in attrs:
                        self.assertFalse(name.startswith("on"), f"{tag} has {name}")
                        if name in {"href", "src"}:
                            cleaned = "".join(ch for ch in (value or "").lower() if ch > " ")
                            self.assertFalse(cleaned.startswith(("javascript:", "vbscript:", "data:")),
                                             f"{tag} {name}={value}")

    def test_ordinary_markdown_still_renders(self):
        out = render_markdown("**bold** [site](https://example.com) [page](/seasons/2025/)\n\n> quote\n\n| a |\n|---|\n| 1 |")
        self.assertIn("<strong>bold</strong>", out)
        self.assertIn('href="https://example.com"', out)
        self.assertIn('href="/seasons/2025/"', out)
        self.assertIn("<blockquote>", out)
        self.assertIn("<table>", out)


class NetworkGuardTests(SimpleTestCase):
    def test_from_import_form_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mod.py"
            path.write_text("from anthropic import Anthropic\nimport requests as r\n")
            found = set(checks._imports(path))
        self.assertIn("anthropic", found)
        self.assertIn("requests", found)

    def test_nothing_reachable_from_a_request_imports_a_client(self):
        reached = checks.web_layer_imports()
        self.assertTrue(any(m == "leagues.views" for m, _ in reached))
        for module, imported in reached:
            for forbidden in checks.FORBIDDEN_IN_WEB_LAYER:
                self.assertFalse(imported == forbidden or imported.startswith(forbidden + "."),
                                 f"{module} imports {imported}")


class ThemeInjectionTests(SimpleTestCase):
    def test_only_plain_values_pass(self):
        self.assertTrue(SAFE_VALUE.fullmatch("#d9a441"))
        self.assertFalse(SAFE_VALUE.fullmatch("red;}</style><script>alert(1)</script>"))
        self.assertFalse(SAFE_VALUE.fullmatch("url(javascript:alert(1))"))


class ConfigTests(SimpleTestCase):
    def test_no_secret_key_in_source(self):
        source = (Path(settings.BASE_DIR) / "config" / "settings.py").read_text()
        self.assertNotIn("django-insecure", source)

    def test_shipped_headers(self):
        vercel = json.loads((Path(settings.BASE_DIR) / "vercel.json").read_text())
        headers = {h["key"]: h["value"] for rule in vercel["headers"] for h in rule["headers"]}
        csp = headers["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")


@override_settings(STORAGES=PLAIN_STATIC)
class QueryValidationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        league = League.objects.create(slug=settings.ACTIVE_LEAGUE, name="Test League",
                                       external_id="0", first_season=2020, last_season=2021)
        Owner.objects.create(league=league, uid="{A}", display_name="a", real_name="Avery Ashby")

    def test_non_numeric_rivalry_query_is_not_a_server_error(self):
        response = Client().get("/rivalries/", {"a": "1;DROP TABLE", "b": "<script>"})
        self.assertEqual(response.status_code, 200)

    def test_numeric_rivalry_query_redirects_to_path(self):
        response = Client().get("/rivalries/", {"a": "3", "b": "7"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/rivalries/3/7/")
