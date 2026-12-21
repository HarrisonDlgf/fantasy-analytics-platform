"""Per-league configuration.

Everything that differs between leagues lives in `leagues/config/<slug>.json`:
the platform, the league id, which seasons to pull, the theme palette, and any
manual identity fixes. Adding a league is a config file plus a data pull -- no
code changes, no template changes.

`ACTIVE_LEAGUE` (env var, default "ridgeline") selects which one a deploy serves, so
two sites run the same image against two databases.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent / "config"


class LeagueConfigError(RuntimeError):
    pass


@lru_cache(maxsize=None)
def load(slug: str) -> dict:
    path = CONFIG_DIR / f"{slug}.json"
    if not path.exists():
        available = ", ".join(sorted(p.stem for p in CONFIG_DIR.glob("*.json"))) or "none"
        raise LeagueConfigError(
            f"No league config at {path}. Available: {available}."
        )
    with path.open() as fh:
        cfg = json.load(fh)

    for required in ("slug", "name", "provider", "external_id", "first_season"):
        if required not in cfg:
            raise LeagueConfigError(f"{path.name} is missing required key '{required}'.")
    return cfg


def available() -> list[str]:
    return sorted(p.stem for p in CONFIG_DIR.glob("*.json"))


def seasons(cfg: dict) -> list[int]:
    return list(range(cfg["first_season"], cfg["last_season"] + 1))


def data_dir(cfg: dict) -> Path:
    return Path(__file__).resolve().parent.parent / "data" / cfg["slug"]


def history_path(cfg: dict) -> Path:
    return data_dir(cfg) / "league_history.json"
