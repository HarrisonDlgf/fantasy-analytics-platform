"""Load manager taglines and bios from content/<slug>/profiles.json.

    python manage.py load_profiles
    python manage.py load_profiles --league nightowl --overwrite

Bios live in the admin, but the admin lives in a SQLite file that gets rebuilt.
Keeping the text in a file under version control means a rebuild restores it
instead of losing it.

By default this only fills fields that are empty, so anything typed into the
admin survives. `--overwrite` makes the file win.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ...models import League, Owner


class Command(BaseCommand):
    help = "Load manager taglines and bios from the league's profiles.json."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Replace taglines and bios already set in the admin.",
        )

    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        league = League.objects.filter(slug=slug).first()
        if league is None:
            raise CommandError(f"League '{slug}' is not seeded.")

        path = Path(settings.BASE_DIR) / "content" / slug / "profiles.json"
        if not path.exists():
            self.stdout.write(self.style.WARNING(f"{path} not found — nothing to load."))
            return

        data = json.loads(path.read_text())
        by_name = {o.name: o for o in league.owners.all()}
        written = skipped = 0

        for name, fields in data.items():
            if name.startswith("_"):
                continue
            owner = by_name.get(name)
            if owner is None:
                self.stdout.write(self.style.WARNING(f"  no manager named '{name}' — skipped"))
                continue

            changed = []
            for field in ("tagline", "bio"):
                value = (fields.get(field) or "").strip()
                if not value:
                    continue
                current = getattr(owner, field)
                if current and not opts["overwrite"]:
                    skipped += 1
                    continue
                if current != value:
                    setattr(owner, field, value)
                    changed.append(field)
            if changed:
                owner.save(update_fields=changed)
                written += 1
                self.stdout.write(f"  {name}: {', '.join(changed)}")

        note = f" ({skipped} left as edited in the admin)" if skipped else ""
        self.stdout.write(self.style.SUCCESS(f"\n{written} profiles updated{note}"))
