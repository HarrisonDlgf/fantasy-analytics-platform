"""Load the rulebook from data/<slug>/rules.json instead of the platform.

    python manage.py load_rules
    python manage.py load_rules --league nightowl --overwrite

`seed_rules` builds the rulebook from live platform settings, which needs league
credentials. A demo league has none, so `make_demo` exports the sections to a
file and this command loads them. Like `seed_rules`, it leaves sections that
already exist alone unless `--overwrite` is passed.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config
from ...models import League, RuleSection


class Command(BaseCommand):
    help = "Load RuleSection rows from data/<slug>/rules.json."

    def add_arguments(self, parser):
        parser.add_argument("--league", default="", help="League slug (default: ACTIVE_LEAGUE).")
        parser.add_argument("--overwrite", action="store_true")

    def handle(self, *args, **opts):
        cfg = league_config.load(opts["league"] or settings.ACTIVE_LEAGUE)
        path = league_config.data_dir(cfg) / "rules.json"
        if not path.exists():
            raise CommandError(f"No rulebook at {path}.")
        league = League.objects.filter(slug=cfg["slug"]).first()
        if league is None:
            raise CommandError("Seed the league first: python manage.py seed_from_json")

        written = skipped = 0
        for i, row in enumerate(json.loads(path.read_text()), start=1):
            if RuleSection.objects.filter(league=league, title=row["title"]).exists() and not opts["overwrite"]:
                skipped += 1
                continue
            RuleSection.objects.update_or_create(
                league=league,
                title=row["title"],
                defaults={"body_markdown": row["body_markdown"], "sort_order": row.get("sort_order", i)},
            )
            written += 1
        self.stdout.write(self.style.SUCCESS(f"{league.name}: {written} sections written, {skipped} left alone"))
