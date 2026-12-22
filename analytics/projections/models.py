"""Candidate forecasters. Each has ``fit(train, target)`` and ``predict(test)``.

Every model sees only the training frame in ``fit``; anything tuned (ridge
alpha, the tilt weight) is chosen by cross-validation *inside* that frame,
grouped by player so one player's cutoffs never sit on both sides of a split.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.model_selection import GridSearchCV, GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import FEATURES, POSITIONS, USAGE_FEATURES


# ---------------------------------------------------------------- helpers
def _standardise(train: np.ndarray, *others: np.ndarray):
    mu = train.mean(axis=0)
    sd = train.std(axis=0, ddof=1) if len(train) > 1 else np.ones(train.shape[1])
    sd = np.where(sd > 0, sd, 1.0)
    return [(x - mu) / sd for x in (train, *others)]


def ols(X: np.ndarray, y: np.ndarray, X_new: np.ndarray, ridge: float = 0.0) -> np.ndarray:
    """Least squares on standardised columns with an unpenalised intercept."""
    Xs, Xn = _standardise(X, X_new)
    A = np.c_[np.ones(len(Xs)), Xs]
    P = np.eye(A.shape[1])
    P[0, 0] = 0.0
    w = np.linalg.solve(A.T @ A + ridge * len(A) * P, A.T @ y)
    return np.c_[np.ones(len(Xn)), Xn] @ w


class PerPosition:
    """Fit one copy of a model per position."""

    def __init__(self, factory, name: str):
        self.factory, self.name, self.fitted = factory, name, {}

    def fit(self, train: pd.DataFrame, target: str):
        self.fitted = {p: self.factory().fit(train[train.pos == p], target)
                       for p in POSITIONS if (train.pos == p).sum() >= 10}
        return self

    def predict(self, test: pd.DataFrame) -> np.ndarray:
        out = np.full(len(test), np.nan)
        for p, model in self.fitted.items():
            m = (test.pos == p).to_numpy()
            if m.any():
                out[m] = model.predict(test[m])
        return out


class Linear:
    """OLS on a column subset. With ``cols=['mkt']`` this is the market,
    linearly recalibrated to the target (the "market" baseline)."""

    def __init__(self, cols, ridge: float = 0.0):
        self.cols, self.ridge = list(cols), ridge

    def fit(self, train, target):
        self.X, self.y = train[self.cols].to_numpy(float), train[target].to_numpy(float)
        return self

    def predict(self, test):
        return ols(self.X, self.y, test[self.cols].to_numpy(float), self.ridge)


class RawMarket:
    """The market projection as published, no recalibration."""

    name = "market_raw"

    def fit(self, train, target):
        return self

    def predict(self, test):
        return test["mkt"].to_numpy(float)


class RidgeCVModel:
    """sklearn Ridge on standardised features; alpha by grouped 5-fold CV on train."""

    ALPHAS = np.logspace(-2, 3, 11)

    def __init__(self, cols=FEATURES):
        self.cols = list(cols)

    def fit(self, train, target):
        search = GridSearchCV(
            make_pipeline(StandardScaler(), Ridge()),
            {"ridge__alpha": self.ALPHAS},
            cv=GroupKFold(n_splits=5),
            scoring="neg_root_mean_squared_error",
        )
        search.fit(train[self.cols].to_numpy(float), train[target].to_numpy(float), groups=train.pid)
        self.model, self.alpha = search.best_estimator_, float(search.best_params_["ridge__alpha"])
        return self

    def predict(self, test):
        return self.model.predict(test[self.cols].to_numpy(float))


# ---------------------------------------------------------------- Huber by gradient descent
def huber_loss(r: np.ndarray, delta: float) -> np.ndarray:
    """H_δ(r) = r²/2 for |r| ≤ δ, δ(|r| − δ/2) otherwise."""
    a = np.abs(r)
    return np.where(a <= delta, 0.5 * r * r, delta * (a - 0.5 * delta))


def huber_gd(X: np.ndarray, y: np.ndarray, delta: float = 4.0, lam: float = 0.01,
             lr: float = 0.1, iters: int = 2500, w0: np.ndarray | None = None):
    """Minimise  J(w) = (1/n) Σ H_δ(x_i·w − y_i) + (λ/2) ||w_{1:}||²  by gradient descent.

    ``X`` must already include a leading column of ones; the intercept ``w_0`` is
    not penalised. Since dH_δ/dr = clip(r, −δ, δ),

        ∇J(w) = (1/n) Xᵀ clip(Xw − y, −δ, δ) + λ [0, w_1, …, w_p].

    Residuals beyond ±δ contribute a constant-magnitude gradient, so a few huge
    weeks (a 50-point outlier) cannot drag the fit the way squared error does.
    Returns the weights and the loss recorded every 250 steps.
    """
    w = np.zeros(X.shape[1]) if w0 is None else w0.astype(float).copy()
    mask = np.r_[0.0, np.ones(X.shape[1] - 1)]
    history = []
    n = len(y)
    for t in range(iters):
        r = X @ w - y
        grad = X.T @ np.clip(r, -delta, delta) / n + lam * mask * w
        w -= lr * grad
        if t % 250 == 0:
            history.append(float(huber_loss(r, delta).mean() + 0.5 * lam * np.sum((mask * w) ** 2)))
    return w, history


class HuberGD:
    """Linear Huber regression on all features plus week-of-season interactions,
    trained by ``huber_gd``. The interactions let trust in the market and in
    expected points change as the season goes on."""

    INTERACT = ("mkt", "xfp_l2", "xfpg", "ppg")

    def __init__(self, cols=FEATURES, delta=4.0, lam=0.01, lr=0.1, iters=2500):
        self.cols, self.delta, self.lam, self.lr, self.iters = list(cols), delta, lam, lr, iters

    def _design(self, df):
        base = df[self.cols].to_numpy(float)
        stage = ((df.c.to_numpy(float) - 3) / 9)[:, None]
        inter = df[list(self.INTERACT)].to_numpy(float) * stage
        return np.c_[base, inter]

    def fit(self, train, target):
        X = self._design(train)
        self.mu = X.mean(axis=0)
        sd = X.std(axis=0, ddof=1)
        self.sd = np.where(sd > 0, sd, 1.0)
        A = np.c_[np.ones(len(X)), (X - self.mu) / self.sd]
        self.w, self.history = huber_gd(A, train[target].to_numpy(float),
                                        self.delta, self.lam, self.lr, self.iters)
        return self

    def predict(self, test):
        X = (self._design(test) - self.mu) / self.sd
        return np.c_[np.ones(len(X)), X] @ self.w


# ---------------------------------------------------------------- gradient boosting
class GBM:
    """Histogram gradient boosting on all positions at once (position as a feature)."""

    name = "gbm"
    PARAMS = dict(max_iter=300, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=40,
                  l2_regularization=1.0, random_state=0)

    def __init__(self, cols=FEATURES):
        self.cols = list(cols) + ["pos_i"]

    @staticmethod
    def _with_pos(df):
        df = df.copy()
        df["pos_i"] = df.pos.map({p: i for i, p in enumerate(POSITIONS)})
        return df

    def fit(self, train, target):
        d = self._with_pos(train)
        self.model = HistGradientBoostingRegressor(**self.PARAMS).fit(d[self.cols], d[target])
        return self

    def predict(self, test):
        return self.model.predict(self._with_pos(test)[self.cols])

    def permutation_importance(self, test, target, repeats=5):
        from sklearn.inspection import permutation_importance
        d = self._with_pos(test)
        pi = permutation_importance(self.model, d[self.cols], d[target], n_repeats=repeats,
                                    random_state=0, scoring="neg_mean_absolute_error")
        return dict(zip(self.cols, pi.importances_mean.round(4).tolist()))


# ---------------------------------------------------------------- market + usage tilt
class UsageTilt:
    """final = market + w · (usage − market), one ``w`` per position.

    ``anchor="recalibrated"`` uses the per-position recalibrated market (the
    ``market`` model); ``anchor="raw"`` uses the published projection as is.
    ``w`` is picked from ``GRID`` by grouped 5-fold CV inside the training
    season: out-of-fold market and usage predictions are blended at each ``w``
    and the lowest-RMSE ``w`` wins. The test season never informs the choice.
    """

    GRID = np.round(np.arange(0.0, 1.0001, 0.05), 2)

    def __init__(self, anchor: str = "recalibrated"):
        if anchor not in ("recalibrated", "raw"):
            raise ValueError(anchor)
        self.anchor = anchor

    def _market(self, train, target):
        return RawMarket() if self.anchor == "raw" else Linear(["mkt"]).fit(train, target)

    def fit(self, train, target):
        y = train[target].to_numpy(float)
        m_oof = np.empty(len(train))
        u_oof = np.empty(len(train))
        for tr, va in GroupKFold(n_splits=5).split(train, groups=train.pid):
            a, b = train.iloc[tr], train.iloc[va]
            m_oof[va] = self._market(a, target).predict(b)
            u_oof[va] = Linear(USAGE_FEATURES).fit(a, target).predict(b)
        rmse = [np.sqrt(np.mean((m_oof + w * (u_oof - m_oof) - y) ** 2)) for w in self.GRID]
        self.w = float(self.GRID[int(np.argmin(rmse))])
        self.market = self._market(train, target)
        self.usage = Linear(USAGE_FEATURES).fit(train, target)
        return self

    def predict(self, test):
        m = self.market.predict(test)
        return m + self.w * (self.usage.predict(test) - m)


def model_suite():
    """Name -> fresh model, in report order."""
    return {
        "market_raw": RawMarket(),
        "market": PerPosition(lambda: Linear(["mkt"]), "market"),
        "usage": PerPosition(lambda: Linear(USAGE_FEATURES), "usage"),
        "ridge": PerPosition(RidgeCVModel, "ridge"),
        "huber_gd": PerPosition(HuberGD, "huber_gd"),
        "gbm": GBM(),
        "tilt": PerPosition(UsageTilt, "tilt"),
        "tilt_raw": PerPosition(lambda: UsageTilt("raw"), "tilt_raw"),
    }
