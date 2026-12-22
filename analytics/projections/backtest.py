"""Leave-one-season-out backtest of projection models against the market.

    python -m analytics.projections.backtest --data data/sleeper-cache --seasons 2024 2025

For each held-out season: fit the expected-points model and every forecaster on
the other season(s), then score predictions on the held-out one. Two targets:

* ``ros`` - points per game played over weeks c+1..17 (rest of season)
* ``nxt`` - points in week c+1

Writes ``results/backtest_<seasons>.json`` (for the website) and a short
``.md`` table next to it.
"""

from __future__ import annotations

import argparse
import json
import time
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from . import features as fx
from .models import model_suite

HERE = Path(__file__).resolve().parent
DEFAULT_CUTOFFS = list(range(3, 13))
LAST_WEEK = 17
MODEL_NOTES = {
    "market_raw": "Sleeper's published projection for week c+1, as is.",
    "market": "Same projection, linearly recalibrated per position on the training season.",
    "usage": "OLS per position on points per game, expected points per game, last-2 expected points, last-2 snap share.",
    "ridge": "Ridge regression per position on all 18 features; alpha by grouped 5-fold CV inside the training season.",
    "huber_gd": "Linear Huber regression (delta 4) per position on all features plus week-of-season interactions, fit by gradient descent.",
    "gbm": "Histogram gradient boosting on all positions (position as a feature).",
    "tilt": "market + w * (usage - market) per position; w picked by grouped CV inside the training season.",
    "tilt_raw": "Same tilt, anchored on the published projection instead of the recalibrated one.",
}


# ---------------------------------------------------------------- folds
def loso_folds(seasons):
    """[(train_seasons, test_season), ...] - each season held out once."""
    seasons = list(seasons)
    return [([s for s in seasons if s != test], test) for test in seasons]


def run_loso(tables: dict, target: str, suite=model_suite, on_fold=None) -> pd.DataFrame:
    """Score every model in ``suite()`` with leave-one-season-out.

    ``tables`` maps season -> cleaned cutoff table *for that fold*; it may also be
    a callable ``(train_seasons, test_season) -> (train_df, test_df)`` when the
    tables depend on the fold (the expected-points model is refit per fold).
    Returns one row per test player-cutoff with a prediction column per model.
    """
    seasons = sorted(tables) if isinstance(tables, dict) else None
    folds = loso_folds(seasons) if seasons else tables.folds
    out = []
    for train_seasons, test_season in folds:
        if callable(tables):
            train, test = tables(train_seasons, test_season)
        else:
            train = pd.concat([tables[s] for s in train_seasons], ignore_index=True)
            test = tables[test_season].reset_index(drop=True)
        assert test_season not in set(train.season), "test season leaked into training"
        assert set(test.season) == {test_season}
        pred = test[["pid", "name", "pos", "season", "c", "mkt", target]].copy()
        models = suite()
        for name, model in models.items():
            pred[name] = model.fit(train, target).predict(test)
        pred["train"] = ",".join(map(str, train_seasons))
        if on_fold:
            on_fold(train_seasons, test_season, models, train, test)
        out.append(pred)
    return pd.concat(out, ignore_index=True)


class FoldTables:
    """Builds fold-specific cutoff tables: the xFP model is fit on training seasons only."""

    def __init__(self, stats: dict, proj: dict, cutoffs: dict, last_week: dict, target: str,
                 points_col: str, market_col: str):
        self.stats, self.proj, self.cutoffs, self.last_week = stats, proj, cutoffs, last_week
        self.target, self.points_col, self.market_col = target, points_col, market_col
        self.folds = loso_folds(sorted(stats))

    def _table(self, season, coefs):
        s = fx.apply_xfp(self.stats[season], coefs)
        t = fx.build_table(s, self.proj[season], self.cutoffs[season], season,
                           self.last_week[season], self.points_col, self.market_col)
        return fx.clean(t, self.target)

    def __call__(self, train_seasons, test_season):
        coefs = fx.fit_xfp(pd.concat([self.stats[s] for s in train_seasons]), self.points_col)
        train = pd.concat([self._table(s, coefs) for s in train_seasons], ignore_index=True)
        return train, self._table(test_season, coefs)


# ---------------------------------------------------------------- metrics
def metrics(pred: np.ndarray, actual: np.ndarray) -> dict:
    e = pred - actual
    r = float(np.corrcoef(pred, actual)[0, 1]) if len(pred) > 2 and np.std(pred) > 0 else float("nan")
    return {"rmse": round(float(np.sqrt(np.mean(e * e))), 3),
            "mae": round(float(np.mean(np.abs(e))), 3),
            "r": round(r, 3), "n": int(len(e))}


def pair_accuracy(df: pd.DataFrame, col: str, target: str, min_market=8.0, max_gap=2.5, min_diff=1.0):
    """Share of 'trade-like' pairs ordered correctly: same season, cutoff and position,
    both projected >= ``min_market``, projections within ``max_gap``, outcomes at
    least ``min_diff`` apart."""
    hit = tot = 0
    for _, g in df[df.mkt >= min_market].groupby(["season", "c", "pos"]):
        m, p, t = g.mkt.to_numpy(), g[col].to_numpy(), g[target].to_numpy()
        i, j = np.triu_indices(len(g), 1)
        keep = (np.abs(m[i] - m[j]) <= max_gap) & (np.abs(t[i] - t[j]) >= min_diff)
        i, j = i[keep], j[keep]
        tot += len(i)
        hit += int(np.sum(np.sign(p[i] - p[j]) == np.sign(t[i] - t[j])))
    return (round(hit / tot, 4) if tot else None), int(tot)


def summarise(pred: pd.DataFrame, target: str, model_names) -> dict:
    y = pred[target].to_numpy(float)
    by_pos = {}
    for pos in [*fx.POSITIONS, "ALL"]:
        m = np.ones(len(pred), bool) if pos == "ALL" else (pred.pos == pos).to_numpy()
        rows = {name: metrics(pred.loc[m, name].to_numpy(float), y[m]) for name in model_names}
        base, raw = rows["market"]["rmse"], rows["market_raw"]["rmse"]
        for name, r in rows.items():
            r["rmse_vs_market_pct"] = round(100 * (r["rmse"] - base) / base, 2)
            r["rmse_vs_market_raw_pct"] = round(100 * (r["rmse"] - raw) / raw, 2)
        by_pos[pos] = rows
    folds = []
    for test_season, g in pred.groupby("season"):
        folds.append({"train": [int(s) for s in g.train.iloc[0].split(",")], "test": int(test_season),
                      "n": int(len(g)),
                      "rmse": {name: metrics(g[name].to_numpy(float), g[target].to_numpy(float))["rmse"]
                               for name in model_names}})
    stages = {}
    for lo, hi in ((3, 5), (6, 9), (10, 12)):
        g = pred[(pred.c >= lo) & (pred.c <= hi)]
        if len(g):
            stages[f"wk{lo}-{hi}"] = {name: metrics(g[name].to_numpy(float), g[target].to_numpy(float))["rmse"]
                                      for name in model_names}
    pairs = {}
    for name in model_names:
        acc, n = pair_accuracy(pred, name, target)
        pairs[name] = acc
    pairs["n_pairs"] = n
    return {"n": int(len(pred)), "by_position": by_pos, "folds": folds,
            "by_stage_rmse": stages, "pair_accuracy": pairs}


# ---------------------------------------------------------------- reporting
def table_text(summary: dict, model_names, title: str) -> str:
    head = f"{'pos':<4} {'n':>5}  " + "  ".join(f"{m:>11}" for m in model_names)
    lines = [title, "RMSE / r", head]
    for pos, rows in summary["by_position"].items():
        n = rows["market"]["n"]
        cells = "  ".join(f"{rows[m]['rmse']:>5.2f}/{rows[m]['r']:.3f}" for m in model_names)
        lines.append(f"{pos:<4} {n:>5}  {cells}")
    return "\n".join(lines)


def markdown(result: dict, model_names) -> str:
    out = [f"# Projection backtest: {', '.join(map(str, result['seasons']))}", "",
           f"Leave-one-season-out, cutoffs weeks {result['cutoffs'][0]}-{result['cutoffs'][-1]}, "
           f"{result['scoring']} scoring. Market = Sleeper's projection for week c+1. "
           f"Filters: {json.dumps(result['filters'])}.", ""]
    for target, label in (("ros", "Rest-of-season points per game"), ("nxt", "Next-week points")):
        s = result["targets"].get(target)
        if not s:
            continue
        out += [f"## {label} (n = {s['n']})", "",
                "| pos | n | " + " | ".join(model_names) + " |",
                "|---|---|" + "---|" * len(model_names)]
        for pos, rows in s["by_position"].items():
            out.append(f"| {pos} | {rows['market']['n']} | " +
                       " | ".join(f"{rows[m]['rmse']:.2f}" for m in model_names) + " |")
        out += ["", "RMSE; lower is better. Pair accuracy (trade-like pairs, n = "
                f"{s['pair_accuracy']['n_pairs']}): " +
                ", ".join(f"{m} {s['pair_accuracy'][m]:.1%}" for m in model_names
                          if s['pair_accuracy'][m] is not None), ""]
    ros = result["targets"].get("ros", {})
    for key, label in (("tilt_weights", "recalibrated market"), ("tilt_raw_weights", "published market")):
        tw = ros.get(key)
        if not tw:
            continue
        out += [f"## Tilt weight w chosen inside the training season ({label})", "",
                "| fold | QB | RB | WR | TE |", "|---|---|---|---|---|"]
        for fold, w in tw.items():
            out.append(f"| {fold} | " + " | ".join(str(w.get(p, "")) for p in fx.POSITIONS) + " |")
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Leave-one-season-out projection backtest.")
    ap.add_argument("--data", default="data/sleeper-cache", help="Directory of cached Sleeper JSON.")
    ap.add_argument("--seasons", type=int, nargs="+", default=[2024, 2025])
    ap.add_argument("--scoring", choices=sorted(fx.SCORING), default="half")
    ap.add_argument("--targets", nargs="+", default=["ros", "nxt"], choices=["ros", "nxt"])
    ap.add_argument("--cutoffs", type=int, nargs="+", default=DEFAULT_CUTOFFS)
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args(argv)
    if len(args.seasons) < 2:
        ap.error("need at least two seasons for leave-one-season-out")
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    t0 = time.time()
    points_col, market_col = fx.SCORING[args.scoring], f"mkt_{args.scoring}"

    stats, proj, cutoffs, last_week = {}, {}, {}, {}
    for s in args.seasons:
        weeks = fx.available_weeks(args.data, "stats", s)
        if not weeks:
            raise SystemExit(f"no stats files for {s} in {args.data}")
        stats[s] = fx.load_stats(args.data, s, weeks)
        proj[s] = fx.load_projections(args.data, s)
        # A partial season (e.g. one still in progress) shortens the target window;
        # keep only cutoffs that leave room for the minimum number of target games.
        last_week[s] = min(LAST_WEEK, max(weeks))
        cutoffs[s] = [c for c in args.cutoffs if c + fx.FILTERS["ros_games_min"] <= last_week[s]]

    names = list(model_suite())
    result = {
        "generated": date.today().isoformat(),
        "data_source": "Sleeper public weekly stats and projections",
        "seasons": args.seasons, "scoring": args.scoring,
        "validation": "leave-one-season-out", "cutoffs": args.cutoffs,
        "cutoffs_by_season": {str(s): cutoffs[s] for s in args.seasons},
        "target_window_last_week": {str(s): last_week[s] for s in args.seasons},
        "market": "Sleeper projection for week c+1 (published before that week)",
        "filters": fx.FILTERS, "features": fx.FEATURES, "usage_features": fx.USAGE_FEATURES,
        "models": MODEL_NOTES, "targets": {},
    }
    for target in args.targets:
        extras = {"tilt_weights": {}, "tilt_raw_weights": {}, "ridge_alpha": {}, "gbm_permutation_importance": {}}

        def on_fold(train_seasons, test_season, models, train, test, target=target, extras=extras):
            key = f"{'+'.join(map(str, train_seasons))}->{test_season}"
            extras["tilt_weights"][key] = {p: m.w for p, m in models["tilt"].fitted.items()}
            extras["tilt_raw_weights"][key] = {p: m.w for p, m in models["tilt_raw"].fitted.items()}
            extras["ridge_alpha"][key] = {p: m.alpha for p, m in models["ridge"].fitted.items()}
            imp = models["gbm"].permutation_importance(test, target)
            extras["gbm_permutation_importance"][key] = dict(
                sorted(imp.items(), key=lambda kv: -kv[1])[:8])

        tables = FoldTables(stats, proj, cutoffs, last_week, target, points_col, market_col)
        pred = run_loso(tables, target, on_fold=on_fold)
        summary = summarise(pred, target, names)
        summary.update(extras)
        result["targets"][target] = summary
        label = "rest-of-season points/game" if target == "ros" else "next-week points"
        print()
        print(table_text(summary, names, f"== target: {label}  (n={summary['n']})"))
        print("pair accuracy:", {k: v for k, v in summary["pair_accuracy"].items()})
        print("tilt weights:", summary["tilt_weights"])
        print("tilt_raw weights:", summary["tilt_raw_weights"])
        print("ridge alpha:", summary["ridge_alpha"])

    result["runtime_seconds"] = round(time.time() - t0, 1)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"backtest_{'_'.join(map(str, args.seasons))}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2))
    (out / f"{stem}.md").write_text(markdown(result, names))
    print(f"\nwrote {out / (stem + '.json')} and .md in {result['runtime_seconds']}s")


if __name__ == "__main__":
    main()
