"""Download Sleeper's public weekly stats and projections into a local cache.

    python -m analytics.projections.fetch_sleeper --seasons 2024 2025 --out data/sleeper-cache

Writes one file per (kind, season, week): ``{kind}_{season}_{week}.json``, each a
list of ``{"pid", "team", "opp", "pos", "name", "st": {...}}`` records, which is
the shape ``features.load_stats`` and ``features.load_projections`` read.

The endpoint is public and needs no key. It is undocumented, so the parser is
defensive: records without a player id are skipped, and missing fields become
empty values rather than errors. Existing files are kept unless ``--force``.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

POSITIONS = ("QB", "RB", "WR", "TE")
URL = "https://api.sleeper.com/{kind}/nfl/{season}/{week}?season_type=regular&{positions}"
HEADERS = {"User-Agent": "projection-backtest/1.0"}


def normalise(raw: list) -> list[dict]:
    """Map Sleeper's response rows onto the cache record shape."""
    rows = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("player_id"):
            continue
        player = item.get("player") or {}
        name = f"{player.get('first_name') or ''} {player.get('last_name') or ''}".strip()
        rows.append({
            "pid": str(item["player_id"]),
            "team": item.get("team"),
            "opp": item.get("opponent"),
            "pos": player.get("position"),
            "name": name,
            "st": item.get("stats") or {},
        })
    return rows


def fetch(kind: str, season: int, week: int, out: Path, force: bool = False) -> Path:
    path = out / f"{kind}_{season}_{week}.json"
    if path.exists() and not force:
        return path
    positions = "&".join(f"position[]={p}" for p in POSITIONS)
    url = URL.format(kind=kind, season=season, week=week, positions=positions)
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = json.load(resp)
    path.write_text(json.dumps(normalise(raw)))
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seasons", type=int, nargs="+", required=True)
    ap.add_argument("--weeks", type=int, nargs="+", default=list(range(1, 19)))
    ap.add_argument("--kinds", nargs="+", default=["stats", "projections"],
                    choices=["stats", "projections"])
    ap.add_argument("--out", default="data/sleeper-cache")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--pause", type=float, default=0.5, help="Seconds between requests.")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for season in args.seasons:
        for week in args.weeks:
            for kind in args.kinds:
                path = fetch(kind, season, week, out, args.force)
                print(path)
                time.sleep(args.pause)


if __name__ == "__main__":
    main()
