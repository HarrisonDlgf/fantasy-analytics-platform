"""Tests for the projection backtest, on small synthetic data.

    python -m unittest analytics.tests.test_projections
"""

from __future__ import annotations

import copy
import json
import random
import tempfile
import unittest
from pathlib import Path

try:
    import numpy as np
    import pandas as pd
    import sklearn  # noqa: F401
    HAVE_STACK = True
except ImportError:  # the web-only environment does not need the modelling stack
    HAVE_STACK = False

if HAVE_STACK:
    from analytics.projections import backtest as bt
    from analytics.projections import features as fx
    from analytics.projections.models import huber_gd


# ---------------------------------------------------------------- synthetic season
def _stat_line(rng, pos):
    st = {"gp": 1.0, "off_snp": float(rng.randint(20, 70)), "tm_off_snp": 70.0}
    if pos == "QB":
        st.update(pass_att=float(rng.randint(25, 45)), pass_rz_att=float(rng.randint(0, 6)),
                  rush_att=float(rng.randint(0, 6)))
    else:
        st.update(rec_tgt=float(rng.randint(0, 11)), rec_rz_tgt=float(rng.randint(0, 2)),
                  rush_att=float(rng.randint(0, 18) if pos == "RB" else 0),
                  rush_rz_att=float(rng.randint(0, 3) if pos == "RB" else 0),
                  rec_td=float(rng.random() < 0.2))
    st["pts_half_ppr"] = round(rng.uniform(2, 25), 1)
    return st


def synthetic_season(seed=0, weeks=8):
    """Two teams x four positions, every player active every week."""
    rng = random.Random(seed)
    players = [(f"{t}{p}", t, p) for t in ("AAA", "BBB") for p in fx.POSITIONS]
    stats = {w: [{"pid": pid, "team": t, "opp": "X", "pos": p, "name": pid, "st": _stat_line(rng, p)}
                 for pid, t, p in players] for w in range(1, weeks + 1)}
    proj = {w: [{"pid": pid, "team": t, "opp": "X", "pos": p, "name": pid,
                 "st": {"pts_half_ppr": round(rng.uniform(5, 20), 2)}}
                for pid, t, p in players] for w in range(1, weeks + 1)}
    return stats, proj


def write_season(directory, season, stats, proj):
    for w, rows in stats.items():
        (Path(directory) / f"stats_{season}_{w}.json").write_text(json.dumps(rows))
    for w, rows in proj.items():
        (Path(directory) / f"projections_{season}_{w}.json").write_text(json.dumps(rows))


@unittest.skipUnless(HAVE_STACK, "numpy / pandas / scikit-learn not installed")
class NoLeakageTests(unittest.TestCase):
    CUTOFF = 4

    def _features(self, stats, proj, coefs):
        with tempfile.TemporaryDirectory() as d:
            write_season(d, 2030, stats, proj)
            s = fx.apply_xfp(fx.load_stats(d, 2030, range(1, 9)), coefs)
            p = fx.load_projections(d, 2030, range(1, 9))
        return (fx.features_at_cutoff(s, p, self.CUTOFF).sort_index(),
                fx.targets_after_cutoff(s, self.CUTOFF).sort_index())

    def setUp(self):
        train_stats, _ = synthetic_season(seed=99)
        with tempfile.TemporaryDirectory() as d:
            write_season(d, 2029, train_stats, {})
            self.coefs = fx.fit_xfp(fx.load_stats(d, 2029, range(1, 9)), "pts_half_ppr")
        self.stats, self.proj = synthetic_season(seed=1)

    def test_features_ignore_everything_after_the_cutoff(self):
        before, targets_before = self._features(self.stats, self.proj, self.coefs)
        stats, proj = copy.deepcopy(self.stats), copy.deepcopy(self.proj)
        rng = random.Random(7)
        for w in range(self.CUTOFF + 1, 9):          # rewrite every later stat line
            for r in stats[w]:
                r["st"] = {k: v * rng.uniform(0, 3) for k, v in r["st"].items()}
            stats[w].append({"pid": "NEW", "team": "AAA", "opp": "X", "pos": "WR", "name": "new",
                             "st": {"off_snp": 60.0, "tm_off_snp": 70.0, "rec_tgt": 15.0,
                                    "pts_half_ppr": 30.0}})
        for w in range(self.CUTOFF + 2, 9):          # and every projection past week c+1
            for r in proj[w]:
                r["st"]["pts_half_ppr"] = 99.0
        after, targets_after = self._features(stats, proj, self.coefs)
        pd.testing.assert_frame_equal(before, after)
        self.assertFalse(targets_before.equals(targets_after), "targets should see later weeks")

    def test_next_week_projection_is_the_only_forward_input(self):
        before, _ = self._features(self.stats, self.proj, self.coefs)
        proj = copy.deepcopy(self.proj)
        for r in proj[self.CUTOFF + 1]:
            r["st"]["pts_half_ppr"] += 1.0
        after, _ = self._features(self.stats, proj, self.coefs)
        np.testing.assert_allclose(after.mkt - before.mkt, 1.0)
        pd.testing.assert_frame_equal(before.drop(columns="mkt"), after.drop(columns="mkt"))


@unittest.skipUnless(HAVE_STACK, "numpy / pandas / scikit-learn not installed")
class HuberGradientDescentTests(unittest.TestCase):
    def test_matches_sklearn_huber_regressor(self):
        """sklearn's HuberRegressor jointly fits a scale σ; for that σ its weights
        minimise the plain Huber loss with δ = ε·σ, which is what huber_gd solves."""
        from sklearn.linear_model import HuberRegressor

        rng = np.random.default_rng(0)
        n = 500
        X = rng.normal(size=(n, 3))
        y = 2.0 + X @ np.array([1.5, -2.0, 0.5]) + rng.normal(size=n)
        y[rng.choice(n, 25, replace=False)] += 20.0           # 5% gross outliers
        ref = HuberRegressor(epsilon=1.35, alpha=1e-10, max_iter=2000, tol=1e-9).fit(X, y)
        w, history = huber_gd(np.c_[np.ones(n), X], y, delta=1.35 * ref.scale_,
                              lam=0.0, lr=0.5, iters=20000)
        np.testing.assert_allclose(w[0], ref.intercept_, atol=2e-3)
        np.testing.assert_allclose(w[1:], ref.coef_, atol=2e-3)
        self.assertLessEqual(history[-1], history[0])

    def test_less_pulled_by_outliers_than_least_squares(self):
        rng = np.random.default_rng(1)
        n = 300
        x = rng.normal(size=n)
        y = 1.0 * x + rng.normal(scale=0.5, size=n)
        y[:15] += 40.0
        A = np.c_[np.ones(n), x]
        w_h, _ = huber_gd(A, y, delta=1.0, lam=0.0, lr=0.5, iters=5000)
        w_ls, *_ = np.linalg.lstsq(A, y, rcond=None)
        self.assertLess(abs(w_h[0]), abs(w_ls[0]))


@unittest.skipUnless(HAVE_STACK, "numpy / pandas / scikit-learn not installed")
class LeaveOneSeasonOutTests(unittest.TestCase):
    def test_folds_hold_each_season_out_once(self):
        folds = bt.loso_folds([2024, 2025, 2026])
        self.assertEqual([t for _, t in folds], [2024, 2025, 2026])
        for train, test in folds:
            self.assertNotIn(test, train)
            self.assertEqual(len(train), 2)

    def _tables(self):
        rng = np.random.default_rng(2)
        tables = {}
        for season in (2023, 2024, 2025):
            n = 40
            tables[season] = pd.DataFrame({
                "pid": [f"p{i}" for i in range(n)], "name": "x", "pos": "WR", "season": season,
                "c": 5, "mkt": rng.uniform(4, 20, n), "ros": rng.uniform(2, 20, n)})
        return tables

    def test_models_never_train_on_the_test_season(self):
        calls = []

        class Spy:
            def fit(self, train, target):
                self.train_seasons = set(train.season)
                return self

            def predict(self, test):
                calls.append((self.train_seasons, set(test.season)))
                return test.mkt.to_numpy(float)

        pred = bt.run_loso(self._tables(), "ros", suite=lambda: {"spy": Spy()})
        self.assertEqual(len(calls), 3)
        for train_seasons, test_seasons in calls:
            self.assertTrue(train_seasons.isdisjoint(test_seasons))
        self.assertEqual(sorted(pred.season.unique()), [2023, 2024, 2025])

    def test_leaky_fold_builder_is_rejected(self):
        tables = self._tables()

        class Leaky:
            folds = bt.loso_folds([2024, 2025])

            def __call__(self, train_seasons, test_season):
                train = pd.concat([tables[s] for s in (2024, 2025)])   # includes the test season
                return train, tables[test_season]

        with self.assertRaises(AssertionError):
            bt.run_loso(Leaky(), "ros", suite=lambda: {})

    def test_expected_points_model_is_fit_on_training_seasons_only(self):
        seen = []
        original = fx.fit_xfp

        def spy_fit(stats, points_col):
            seen.append(set(stats.season))
            return original(stats, points_col)

        with tempfile.TemporaryDirectory() as d:
            stats, proj = {}, {}
            for i, season in enumerate((2030, 2031)):
                s, p = synthetic_season(seed=i, weeks=8)
                write_season(d, season, s, p)
                stats[season] = fx.load_stats(d, season, range(1, 9))
                proj[season] = fx.load_projections(d, season, range(1, 9))
        tables = bt.FoldTables(stats, proj, {2030: [3], 2031: [3]}, {2030: 8, 2031: 8},
                               "ros", "pts_half_ppr", "mkt_half")
        fx.fit_xfp = spy_fit
        try:
            for train_seasons, test_season in tables.folds:
                tables(train_seasons, test_season)
        finally:
            fx.fit_xfp = original
        self.assertEqual(seen, [{2031}, {2030}])


if __name__ == "__main__":
    unittest.main()
