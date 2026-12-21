"""Load hand-written recaps from markdown files into the database.

    python manage.py load_recaps
    python manage.py load_recaps --year 2025

Files live at `content/<slug>/seasons/<year>.md` for a season recap, and
`content/<slug>/teams/<year>/<owner-uid-or-name>.md` for a per-team one. An
optional `# Headline` on the first line becomes the recap's headline; everything
after it is the body.

This is the alternative to `draft_recaps` -- same `Recap` rows, no API involved.
Files are the source of truth, so recaps live in the repo, diff like code, and
survive a database rebuild.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ... import league_config
from ...models import League, Owner, Recap, Season


class Command(BaseCommand):
    help = "Load recaps from content/<slug>/ markdown files."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument("--year", type=int, default=None)

    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)
        league = League.objects.get(slug=cfg["slug"])
        root = Path(settings.BASE_DIR) / "content" / slug

        if not root.exists():
            raise CommandError(f"No content directory at {root}")

        loaded = 0
        for path in sorted((root / "seasons").glob("*.md")):
            year = int(path.stem)
            if opts["year"] and year != opts["year"]:
                continue
            season = Season.objects.filter(league=league, year=year).first()
            if season is None:
                self.stdout.write(self.style.WARNING(f"  {year}: no such season, skipped"))
                continue
            headline, body = self._parse(path)
            Recap.objects.update_or_create(
                season=season,
                owner=None,
                defaults={
                    "headline": headline,
                    "body_markdown": body,
                    "is_ai_generated": False,
                    "edited_at": timezone.now(),
                },
            )
            loaded += 1
            self.stdout.write(f"  {year} season recap ({len(body.split())} words)")

        teams_root = root / "teams"
        if teams_root.exists():
            for path in sorted(teams_root.glob("*/*.md")):
                year = int(path.parent.name)
                if opts["year"] and year != opts["year"]:
                    continue
                season = Season.objects.filter(league=league, year=year).first()
                owner = self._owner(league, path.stem)
                if season is None or owner is None:
                    self.stdout.write(
                        self.style.WARNING(f"  {year}/{path.stem}: no match, skipped")
                    )
                    continue
                headline, body = self._parse(path)
                Recap.objects.update_or_create(
                    season=season,
                    owner=owner,
                    defaults={
                        "headline": headline,
                        "body_markdown": body,
                        "is_ai_generated": False,
                        "edited_at": timezone.now(),
                    },
                )
                loaded += 1
                self.stdout.write(f"  {year} {owner.name}")

        self.stdout.write(self.style.SUCCESS(f"\n{loaded} recaps loaded from {root}"))

    @staticmethod
    def _parse(path: Path) -> tuple[str, str]:
        text = path.read_text().strip()
        lines = text.split("\n")
        if lines and lines[0].startswith("# "):
            return lines[0][2:].strip(), "\n".join(lines[1:]).strip()
        return "", text

    @staticmethod
    def _owner(league: League, stem: str) -> Owner | None:
        by_uid = Owner.objects.filter(league=league, uid=stem).first()
        if by_uid:
            return by_uid
        name = stem.replace("-", " ")
        return Owner.objects.filter(league=league, real_name__iexact=name).first()
