"""Re-pull a league's full history from its platform and rewrite the JSON.

    python manage.py refresh_league                 # active league, all seasons
    python manage.py refresh_league --league ridgeline
    python manage.py refresh_league --years 2025 2026
    python manage.py refresh_league --probe          # find the true first season

Dispatches on the league config's `provider`, so ESPN and Sleeper leagues both
refresh with the same command.

The JSON on disk stays the source of truth for numbers; `seed_from_json` loads
it into the database. Keeping those steps separate means a bad pull never
half-writes the site, and the site can be rebuilt offline.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ... import league_config
from ...ingest.espn import ESPNProvider
from ...ingest.sleeper import SleeperProvider


class Command(BaseCommand):
    help = "Pull league history from the platform API into data/<slug>/league_history.json"

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None, help="League slug (default: ACTIVE_LEAGUE)")
        parser.add_argument("--years", nargs="+", type=int, default=None)
        parser.add_argument(
            "--probe",
            action="store_true",
            help="Report the earliest season that exists, then exit.",
        )

    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        cfg = league_config.load(slug)

        if cfg["provider"] == "sleeper":
            return self._sleeper(cfg, opts)
        if cfg["provider"] != "espn":
            raise CommandError(f"Unknown provider '{cfg['provider']}'.")

        provider = ESPNProvider(all_weeks=self._all_weeks(cfg, opts))

        if opts["probe"]:
            first = provider.probe_first_season(
                cfg["external_id"], earliest=2005, latest=cfg["last_season"]
            )
            self.stdout.write(
                self.style.SUCCESS(f"Earliest season available for {slug}: {first}")
            )
            return

        years = opts["years"] or league_config.seasons(cfg)
        if cfg.get("current_season") and not opts["years"]:
            years = years + [cfg["current_season"]]

        snapshot = provider.fetch_league(
            slug=cfg["slug"], name=cfg["name"], external_id=cfg["external_id"], years=[]
        )

        for year in years:
            try:
                season = provider.fetch_season(cfg["external_id"], year)
            except Exception as exc:  # noqa: BLE001 - report and keep going
                self.stdout.write(self.style.WARNING(f"  {year}  skipped ({exc})"))
                continue
            snapshot.seasons.append(season)
            self.stdout.write(
                f"  {year}  {season.team_count:>2} teams, "
                f"{len(season.matchups):>3} matchups, "
                f"{len(season.divisions)} divisions  [{season.league_name}]"
            )

        if not snapshot.seasons:
            raise CommandError("No seasons could be fetched.")

        out = league_config.history_path(cfg)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(snapshot.to_dict(), indent=2))

        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {len(snapshot.seasons)} seasons "
                f"({snapshot.seasons[0].year}-{snapshot.seasons[-1].year}) to {out}"
            )
        )

    @staticmethod
    def _all_weeks(cfg, opts) -> bool:
        """Pull every week's lineups, or just the playoffs.

        The record book cites games from any week, so it needs the lot; the
        bracket alone only needs the playoff weeks.
        """
        return bool(opts.get("all_weeks") or cfg.get("roster_weeks") == "all")

    def _sleeper(self, cfg, opts):
        """Sleeper stores each season as its own league id, chained backwards."""
        provider = SleeperProvider(all_weeks=self._all_weeks(cfg, opts))
        external = cfg["external_id"]

        if opts["probe"]:
            found = provider.seasons_available(external)
            self.stdout.write(
                self.style.SUCCESS(f"Seasons available: {found[0]}-{found[-1]} ({len(found)})")
            )
            return

        snapshot = provider.fetch_league(
            slug=cfg["slug"], name=cfg["name"], external_id=external, years=opts["years"]
        )
        for season in snapshot.seasons:
            self.stdout.write(
                f"  {season.year}  {season.team_count:>2} teams, "
                f"{len(season.matchups):>3} matchups, "
                f"{sum(len(t.rosters) for t in season.teams)} lineups  [{season.league_name}]"
            )
        if not snapshot.seasons:
            raise CommandError("No seasons could be fetched.")

        out = league_config.history_path(cfg)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(snapshot.to_dict(), indent=2))
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {len(snapshot.seasons)} seasons "
                f"({snapshot.seasons[0].year}-{snapshot.seasons[-1].year}) to {out}"
            )
        )
