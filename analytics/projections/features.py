"""Weekly stat lines -> one row per (player, cutoff week).

A *cutoff* ``c`` is the moment after week ``c`` has been played. Every feature in
a cutoff row is computed from stat lines in weeks ``<= c`` plus the market
projection for weeks ``c`` and ``c + 1`` (both published before week ``c + 1``
kicks off). Targets come only from weeks ``> c``. ``features_at_cutoff`` drops
everything after the cutoff before computing anything, so the separation is
structural rather than a convention.

Data note: Sleeper's ``rec_air_yd`` counts air yards on *completed* catches only
(``rec_air_yd + rec_yar == rec_yd``), so it is an outcome, not a measure of
target depth. It is deliberately left out of the opportunity model below.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

POSITIONS = ("QB", "RB", "WR", "TE")
SCORING = {"half": "pts_half_ppr", "ppr": "pts_ppr", "std": "pts_std"}
STAT_KEYS = (
    "gp", "off_snp", "tm_off_snp", "rec_tgt", "rec_rz_tgt", "rec", "rec_yd", "rec_td",
    "rush_att", "rush_rz_att", "rush_yd", "rush_td", "pass_att", "pass_cmp", "pass_yd",
    "pass_td", "pass_int", "pass_rz_att", "fum_lost", "pts_half_ppr", "pts_ppr", "pts_std",
)

# Opportunity counts that drive expected fantasy points (xFP), per position.
XFP_FEATURES = {
    "QB": ["pass_nrz", "pass_rz_att", "rush_att", "rush_rz_att"],
    "RB": ["car_nrz", "rush_rz_att", "tgt_nrz", "rec_rz_tgt"],
    "WR": ["tgt_nrz", "rec_rz_tgt", "car_nrz", "rush_rz_att"],
    "TE": ["tgt_nrz", "rec_rz_tgt"],
}

# Model inputs. `mkt` is the market projection for week c+1; `c` is the cutoff.
FEATURES = [
    "mkt", "mkt_prev", "ppg", "ppg_l2", "xfpg", "xfp_l2", "xfp_l3", "snap", "snap_l2",
    "tgt_sh", "tgt_l2", "car_sh", "car_l2", "rz", "td_pts", "eff", "g", "c",
]
# The compact "usage" model: production, expected production, and recent role.
USAGE_FEATURES = ["ppg", "xfpg", "xfp_l2", "snap_l2"]
TARGETS = ["ros", "ros_g", "nxt"]


# ---------------------------------------------------------------- loading
def _records(data_dir, kind, season, week):
    path = Path(data_dir) / f"{kind}_{season}_{week}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def available_weeks(data_dir, kind, season, weeks=range(1, 19)):
    return [w for w in weeks if (Path(data_dir) / f"{kind}_{season}_{w}.json").exists()]


def frame_from_records(records_by_week: dict, season: int) -> pd.DataFrame:
    """``{week: [record, ...]}`` -> flat DataFrame of the stat keys we use."""
    rows = []
    for week, records in records_by_week.items():
        for r in records or []:
            st = r.get("st") or {}
            row = {"pid": str(r.get("pid")), "name": r.get("name"), "pos": r.get("pos"),
                   "team": r.get("team"), "season": season, "week": int(week)}
            for k in STAT_KEYS:
                row[k] = float(st.get(k) or 0)
            rows.append(row)
    cols = ["pid", "name", "pos", "team", "season", "week", *STAT_KEYS]
    return pd.DataFrame(rows, columns=cols)


def prepare_stats(df: pd.DataFrame) -> pd.DataFrame:
    """Keep skill-position lines with any involvement and add per-week team shares.

    Shares use same-week team totals only (target share = targets / team targets
    that week), so they never mix information across weeks.
    """
    df = df[df.pos.isin(POSITIONS)]
    involved = (df.off_snp > 0) | (df.gp > 0) | (df.rec_tgt > 0) | (df.rush_att > 0) | (df.pass_att > 0)
    df = df[involved].copy()
    g = df.groupby(["team", "week"])
    df["tgt_sh"] = df.rec_tgt / g.rec_tgt.transform("sum").replace(0, np.nan)
    df["car_sh"] = df.rush_att / g.rush_att.transform("sum").replace(0, np.nan)
    df["snap_sh"] = df.off_snp / df.tm_off_snp.replace(0, np.nan)
    df["tgt_nrz"] = df.rec_tgt - df.rec_rz_tgt
    df["car_nrz"] = df.rush_att - df.rush_rz_att
    df["pass_nrz"] = df.pass_att - df.pass_rz_att
    return df.fillna(0)


def load_stats(data_dir, season, weeks=range(1, 19)) -> pd.DataFrame:
    recs = {w: _records(data_dir, "stats", season, w) for w in weeks}
    return prepare_stats(frame_from_records({w: r for w, r in recs.items() if r is not None}, season))


def load_projections(data_dir, season, weeks=range(1, 19)) -> pd.DataFrame:
    recs = {w: _records(data_dir, "projections", season, w) for w in weeks}
    df = frame_from_records({w: r for w, r in recs.items() if r is not None}, season)
    df = df.drop_duplicates(["pid", "week"])
    return df[["pid", "season", "week", "pts_half_ppr", "pts_ppr", "pts_std"]].rename(
        columns={"pts_half_ppr": "mkt_half", "pts_ppr": "mkt_ppr", "pts_std": "mkt_std"})


# ---------------------------------------------------------------- expected points
def fit_xfp(stats: pd.DataFrame, points_col: str) -> dict:
    """OLS of same-week fantasy points on opportunity counts, per position.

    Fit on the training season only; the coefficients are then applied to both
    seasons, so the test season never informs them.
    """
    coefs = {}
    for pos, cols in XFP_FEATURES.items():
        d = stats[stats.pos == pos]
        if len(d) <= len(cols):
            coefs[pos] = (cols, np.zeros(len(cols) + 1))
            continue
        X = np.c_[np.ones(len(d)), d[cols].to_numpy(float)]
        beta, *_ = np.linalg.lstsq(X, d[points_col].to_numpy(float), rcond=None)
        coefs[pos] = (cols, beta)
    return coefs


def apply_xfp(stats: pd.DataFrame, coefs: dict) -> pd.DataFrame:
    df = stats.copy()
    df["xfp"] = 0.0
    for pos, (cols, beta) in coefs.items():
        m = df.pos == pos
        if m.any():
            df.loc[m, "xfp"] = beta[0] + df.loc[m, cols].to_numpy(float) @ beta[1:]
    return df


# ---------------------------------------------------------------- cutoff rows
def _played(stats):
    return stats[(stats.off_snp > 0) | (stats.pass_att > 0)]


def features_at_cutoff(stats: pd.DataFrame, proj: pd.DataFrame | None, c: int,
                       points_col: str = "pts_half_ppr", market_col: str = "mkt_half") -> pd.DataFrame:
    """Feature row per player at cutoff ``c``. Reads nothing from weeks after ``c``
    except the market projection for week ``c + 1``."""
    pre = _played(stats[stats.week <= c]).sort_values(["pid", "week"])
    g = pre.groupby("pid")
    n = g.size()
    F = pd.DataFrame({
        "name": g.name.last(), "pos": g.pos.last(), "team": g.team.last(),
        "g": n,
        "ppg": g[points_col].mean(),
        "xfpg": g.xfp.mean(),
        "snap": g.snap_sh.mean(),
        "tgt_sh": g.tgt_sh.mean(),
        "car_sh": g.car_sh.mean(),
        "rz": (g.rush_rz_att.sum() + g.rec_rz_tgt.sum() + 0.2 * g.pass_rz_att.sum()) / n,
        "td_pts": (g.rec_td.sum() + g.rush_td.sum()) * 6 / n,
    })
    last2 = pre.groupby("pid").tail(2).groupby("pid")
    last3 = pre.groupby("pid").tail(3).groupby("pid")
    F["xfp_l2"] = last2.xfp.mean()
    F["snap_l2"] = last2.snap_sh.mean()
    F["ppg_l2"] = last2[points_col].mean()
    F["tgt_l2"] = last2.tgt_sh.mean()
    F["car_l2"] = last2.car_sh.mean()
    F["xfp_l3"] = last3.xfp.mean()
    F["eff"] = F.ppg - F.xfpg
    if proj is not None and len(proj):
        p = proj[proj.week.isin([c, c + 1])]
        F["mkt"] = p[p.week == c + 1].set_index("pid")[market_col]
        F["mkt_prev"] = p[p.week == c].set_index("pid")[market_col]
    else:
        F["mkt"] = np.nan
        F["mkt_prev"] = np.nan
    F["c"] = c
    return F


def targets_after_cutoff(stats: pd.DataFrame, c: int, last_week: int = 17,
                         points_col: str = "pts_half_ppr") -> pd.DataFrame:
    """Rest-of-season points per game played (weeks c+1..last_week) and next-week points."""
    post = _played(stats[(stats.week > c) & (stats.week <= last_week)])
    g = post.groupby("pid")
    T = pd.DataFrame({"ros": g[points_col].mean(), "ros_g": g.size()})
    T["nxt"] = post[post.week == c + 1].drop_duplicates("pid").set_index("pid")[points_col]
    return T


def build_table(stats: pd.DataFrame, proj: pd.DataFrame, cutoffs, season: int,
                last_week: int = 17, points_col: str = "pts_half_ppr",
                market_col: str = "mkt_half") -> pd.DataFrame:
    """Stack cutoff rows for one season. ``stats`` must already carry ``xfp``."""
    parts = []
    for c in cutoffs:
        F = features_at_cutoff(stats, proj, c, points_col, market_col)
        T = targets_after_cutoff(stats, c, last_week, points_col)
        parts.append(F.join(T, how="left"))
    out = pd.concat(parts) if parts else pd.DataFrame(columns=FEATURES + TARGETS)
    out["season"] = season
    return out.reset_index().rename(columns={"index": "pid"})


# ---------------------------------------------------------------- sample filter
FILTERS = {
    "positions": list(POSITIONS),
    "market_min": 4.0,          # market projection for week c+1 (excludes byes, injuries, fringe)
    "games_before_min": 2,      # games with an offensive snap through week c
    "ros_games_min": 4,         # games with an offensive snap in weeks c+1..17 (ROS target only)
    "next_week": "player must play in week c+1 (next-week target only)",
    "played": "a 'game' is a week with off_snp > 0 or pass_att > 0",
}


def clean(table: pd.DataFrame, target: str, filters: dict = FILTERS) -> pd.DataFrame:
    T = table[(table.mkt >= filters["market_min"]) & (table.g >= filters["games_before_min"])].copy()
    T = T[T.pos.isin(filters["positions"])]
    T["mkt_prev"] = T.mkt_prev.fillna(T.mkt)
    if target == "ros":
        T = T[T.ros_g >= filters["ros_games_min"]]
    return T.dropna(subset=[target] + FEATURES)
