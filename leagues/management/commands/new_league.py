"""Scaffold a config file for a new league, probing the platform for the facts.

    python manage.py new_league --slug shivabowl --name "The Shiva Bowl" \\
        --provider espn --external-id 987654

Writes `leagues/config/<slug>.json` with the true first season, the current
season, and a copy of the default theme. From there:

    ACTIVE_LEAGUE=<slug> python manage.py migrate
    ACTIVE_LEAGUE=<slug> python manage.py refresh_espn
    ACTIVE_LEAGUE=<slug> python manage.py seed_from_json
    ACTIVE_LEAGUE=<slug> python manage.py runserver

Each league gets its own database (`db.<slug>.sqlite3` by default), so two
deploys of this same codebase serve two sites with no shared state.
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from ... import league_config
from ...ingest.espn import ESPNProvider

DEFAULT_THEME = {
    "_comment": "Validate data colors against the dark surface before changing them.",
    "accent": "#d9a441",
    "accent_soft": "#f0c874",
    "accent_ink": "#171003",
    "surface": "#111417",
    "surface_raised": "#171b20",
    "surface_sunken": "#0b0d0f",
    "hairline": "#252b31",
    "text": "#eef1f3",
    "text_dim": "#9aa5ae",
    "text_faint": "#6b757d",
    "positive": "#2ba476",
    "negative": "#d45549",
    "diverge_high": "#3e8fd8",
    "diverge_low": "#d2703a",
    "diverge_mid": "#39414a",
    "cat_1": "#b08430",
    "cat_2": "#5195e8",
    "cat_3": "#2fa87a",
    "cat_4": "#a972dd",
}


class Command(BaseCommand):
    help = "Create leagues/config/<slug>.json for a new league."

    def add_arguments(self, parser):
        parser.add_argument("--slug", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--external-id", required=True)
        parser.add_argument("--provider", default="espn", choices=["espn", "sleeper"])
        parser.add_argument("--short-name", default="")
        parser.add_argument("--tagline", default="")
        parser.add_argument(
            "--first-season",
            type=int,
            default=None,
            help="Skip the probe and use this year as the first season.",
        )
        parser.add_argument("--last-season", type=int, default=None)
        parser.add_argument("--current-season", type=int, default=None)
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **opts):
        slug = opts["slug"]
        path = league_config.CONFIG_DIR / f"{slug}.json"
        if path.exists() and not opts["force"]:
            raise CommandError(f"{path} already exists. Pass --force to overwrite.")

        if opts["provider"] == "sleeper":
            raise CommandError(
                "The Sleeper provider is a stub — see leagues/ingest/sleeper.py for "
                "the endpoint mapping before scaffolding a Sleeper league."
            )

        current = opts["current_season"]
        last = opts["last_season"]
        first = opts["first_season"]

        if first is None or last is None or current is None:
            self.stdout.write("Probing the platform for available seasons...")
            provider = ESPNProvider()
            found = [
                year
                for year in range(2005, 2036)
                if self._exists(provider, opts["external_id"], year)
            ]
            if not found:
                raise CommandError(
                    f"No seasons found for league {opts['external_id']}. "
                    "Check the id and that ESPN_S2 / ESPN_SWID cover this league."
                )
            first = first if first is not None else found[0]
            current = current if current is not None else found[-1]
            # The newest year is usually the in-progress one; history stops before it.
            last = last if last is not None else (found[-2] if len(found) > 1 else found[-1])
            self.stdout.write(f"  found {found[0]}–{found[-1]} ({len(found)} seasons)")

        cfg = {
            "slug": slug,
            "name": opts["name"],
            "short_name": opts["short_name"] or opts["name"],
            "tagline": opts["tagline"],
            "provider": opts["provider"],
            "external_id": str(opts["external_id"]),
            "first_season": first,
            "last_season": last,
            "current_season": current,
            "former_names": {},
            "theme": dict(DEFAULT_THEME),
            "identity": {
                "_comment": (
                    "People merge automatically by platform uid, then by identical real "
                    "name across non-overlapping seasons. Add the rest here after "
                    "seeding — the seed output names anyone still unmerged."
                ),
                "merge_groups": [],
                "never_merge": [],
                "name_overrides": {},
                "exclude_uids": [],
            },
        }

        path.write_text(json.dumps(cfg, indent=2) + "\n")
        league_config.load.cache_clear()

        self.stdout.write(self.style.SUCCESS(f"\nWrote {path}"))
        self.stdout.write(
            f"\nNext:\n"
            f"  ACTIVE_LEAGUE={slug} python manage.py migrate\n"
            f"  ACTIVE_LEAGUE={slug} python manage.py refresh_espn\n"
            f"  ACTIVE_LEAGUE={slug} python manage.py seed_from_json\n"
            f"  ACTIVE_LEAGUE={slug} python manage.py runserver 8010\n"
        )

    @staticmethod
    def _exists(provider: ESPNProvider, external_id: str, year: int) -> bool:
        from espn_api.football import League as ESPNLeague

        try:
            ESPNLeague(
                league_id=int(external_id),
                year=year,
                espn_s2=provider.espn_s2,
                swid=provider.swid,
            )
            return True
        except Exception:
            return False
