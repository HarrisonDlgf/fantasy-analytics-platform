"""Export the whole site as static HTML, ready for any free static host.

    python manage.py build_static
    ACTIVE_LEAGUE=other python manage.py build_static --out dist/other

Nothing on this site is per-visitor: every number is precomputed at seed time and
every page is the same for everyone. So it doesn't need a server at all — the
Django app stays on your laptop as the CMS, and what gets published is plain
files. No cold starts, no database to expire, no runtime that can leak a key.

The workflow is: edit in the admin locally -> `build_static` -> deploy `dist/`.

Every URL variant is a real path (see `leagues/urls.py`), so nothing depends on
query-string routing that a static host can't do.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.test import Client
from django.urls import reverse

from ... import league_config
from ...models import League, Owner, Season


class Command(BaseCommand):
    help = "Render every page to static HTML in dist/<slug>/."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument("--out", default=None, help="Output dir (default dist/<slug>)")
        parser.add_argument(
            "--skip-rivalries",
            action="store_true",
            help="Skip the per-pair rivalry pages (N*(N-1)/2 of them).",
        )

    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        league = League.objects.filter(slug=slug).first()
        if league is None:
            raise CommandError(f"League '{slug}' is not seeded.")

        out = Path(opts["out"] or (Path(settings.BASE_DIR) / "dist" / slug))
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)

        self.stdout.write(f"Building {league.name} -> {out}")

        # Hashed static filenames are pointless here and make the output harder
        # to diff, so build with the plain storage.
        static_root = Path(settings.BASE_DIR) / "staticfiles"
        with self.settings_override():
            call_command("collectstatic", interactive=False, verbosity=0, clear=True)
            urls = self._urls(league, skip_rivalries=opts["skip_rivalries"])
            written = self._render(urls, out)

        self._copy_tree(static_root, out / "static")
        # The Django admin doesn't exist on a static host, so its 1.7 MB of CSS
        # and jQuery is dead weight that also advertises an admin that isn't
        # there. collectstatic pulls it in; drop it on the way out.
        shutil.rmtree(out / "static" / "admin", ignore_errors=True)
        # Uploaded avatars are photos of real people; a demo league never ships them.
        media = Path(settings.MEDIA_ROOT)
        if media.exists() and not league_config.load(league.slug).get("demo"):
            self._copy_tree(media, out / "media")

        (out / ".nojekyll").touch()  # so GitHub Pages serves /static/ untouched
        self._write_host_files(out)

        size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{written} pages, {size / 1_048_576:.1f} MB in {out}\n"
                f"Deploy that folder to Vercel, Cloudflare Pages, Netlify or "
                f"GitHub Pages — all free, all static, no server."
            )
        )

    # -- helpers ---------------------------------------------------------

    def settings_override(self):
        from django.test import override_settings

        return override_settings(
            DEBUG=False,
            STORAGES={
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            },
            ALLOWED_HOSTS=["testserver", "*"],
        )

    def _urls(self, league: League, skip_rivalries: bool) -> list[str]:
        urls = [
            reverse("leagues:home"),
            reverse("leagues:managers"),
            reverse("leagues:records"),
            reverse("leagues:records_scoped", args=["all"]),
            reverse("leagues:standings"),
            reverse("leagues:standings_scoped", args=["all"]),
            reverse("leagues:seasons"),
            reverse("leagues:recaps"),
            reverse("leagues:rivalries"),
            reverse("leagues:rules"),
            reverse("leagues:models"),
            reverse("leagues:drafts"),
        ]
        urls += [
            reverse("leagues:manager_detail", args=[o.pk])
            for o in Owner.objects.filter(league=league, is_manager=True)
        ]
        urls += [
            reverse("leagues:season_detail", args=[s.year])
            for s in Season.objects.filter(league=league)
        ]
        urls += [
            reverse("leagues:recaps_year", args=[s.year])
            for s in Season.objects.filter(league=league, is_complete=True)
        ]
        urls += [
            reverse("leagues:season_odds", args=[s.year])
            for s in Season.objects.filter(league=league, is_complete=True).exclude(reg_season_weeks=0)
        ]
        urls += [
            reverse("leagues:draft", args=[s.year])
            for s in Season.objects.filter(league=league).exclude(draft_rounds=0)
        ]

        if not skip_rivalries:
            managers = list(Owner.objects.filter(league=league, is_manager=True))
            for i, a in enumerate(managers):
                for b in managers[i + 1 :]:
                    # Both directions, so a link from either manager's page works.
                    urls.append(reverse("leagues:rivalry_detail", args=[a.pk, b.pk]))
                    urls.append(reverse("leagues:rivalry_detail", args=[b.pk, a.pk]))
        return urls

    def _render(self, urls: list[str], out: Path) -> int:
        client = Client()
        written = 0
        for url in urls:
            response = client.get(url)
            if response.status_code != 200:
                self.stdout.write(
                    self.style.WARNING(f"  {url} -> {response.status_code}, skipped")
                )
                continue
            target = out / url.strip("/") / "index.html" if url != "/" else out / "index.html"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(response.content)
            written += 1
            if written % 50 == 0:
                self.stdout.write(f"  {written} pages...")
        return written

    @staticmethod
    def _copy_tree(src: Path, dest: Path) -> None:
        if src.exists():
            shutil.copytree(src, dest, dirs_exist_ok=True)

    @staticmethod
    def _write_host_files(out: Path) -> None:
        """A 404 page and cache headers, in the format static hosts read.

        Cloudflare Pages, Netlify and GitHub Pages all serve `404.html` for an
        unknown path; Pages and Netlify both read `_headers`. Page HTML is
        revalidated every time because a rebuild changes it, while `/static/`
        is content that only changes when the CSS does -- but the filenames
        aren't hashed here, so it gets an hour rather than a year.
        """
        # Pages are served at extensionless paths (`/managers/`), so a
        # `/*.html` rule never matches them and they inherit the edge default --
        # which serves a stale page after a rebuild. Revalidate everything by
        # default and let /static/ opt back into caching.
        # One source of truth for security and cache headers: vercel.json at the
        # repo root. It ships inside the output (Vercel reads it from the deployed
        # folder) and is translated to `_headers` for Cloudflare Pages / Netlify.
        vercel = json.loads((Path(settings.BASE_DIR) / "vercel.json").read_text())
        (out / "vercel.json").write_text(json.dumps(vercel, indent=2) + "\n")
        lines = []
        for rule in vercel.get("headers", []):
            lines.append(rule["source"].replace("(.*)", "*"))
            lines += [f"  {h['key']}: {h['value']}" for h in rule["headers"]]
        (out / "_headers").write_text("\n".join(lines) + "\n")

        index = out / "index.html"
        if not index.exists():
            return
        # Reuse the real chrome so a wrong URL still looks like the site.
        html = index.read_text(errors="ignore")
        start, end = html.find("<main>"), html.find("</main>")
        if start == -1 or end == -1:
            return
        body = (
            '<main><div class="hero"><div class="wrap">'
            '<div class="eyebrow">404</div>'
            '<h1 style="margin-top:10px">No such page</h1>'
            '<p style="color:var(--text-dim);margin-top:12px">'
            'That URL isn\'t part of this league\'s history. '
            '<a href="/" style="color:var(--accent)">Back to the home page</a>.</p>'
            "</div></div></main>"
        )
        (out / "404.html").write_text(html[:start] + body + html[end + len("</main>"):])
