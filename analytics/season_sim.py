"""Monte Carlo season and playoff simulator.

Given a league's results through some week, how likely is each team to make the
playoffs, earn a bye, and win the title? The answer comes from simulating the
rest of the season many times, so the model only has to answer one smaller
question: *how many points will each team score in a given week?*

Scoring model (empirical Bayes, normal-normal)
----------------------------------------------
Each team has a true weekly scoring level ``mu_i``. A week's score is noise
around it::

    score_iw ~ Normal(mu_i, sigma^2)        mu_i ~ Normal(m, tau^2)

``m`` is this season's league average so far, ``sigma`` the week-to-week spread
of one team's scores, ``tau`` the spread of true talent between teams. After
``n`` games with average ``xbar`` the posterior is conjugate::

    precision = n / sigma^2 + 1 / tau^2
    mu_i | data ~ Normal((n * xbar / sigma^2 + m / tau^2) / precision, 1 / precision)

which is shrinkage toward the league average with weight ``k = sigma^2 / tau^2``
games of "prior". Each simulation draws ``mu_i`` from that posterior first and
then draws weekly scores, so early-season odds carry the uncertainty about how
good a team really is, not only week-to-week luck. Without that step a 2-0 team
looks like a lock after two weeks.

``sigma / m`` and ``tau / m`` are estimated from *other* seasons of the same
league (see :func:`fit_priors`), so a backtest never sees the season it is
predicting.

Standings and bracket
---------------------
Standings rank by wins (ties count half), then points for. If the league seeds
division winners first, they take the top seeds. The top ``playoff_teams`` make
a single-elimination bracket; when the field is not a power of two the top seeds
get byes. Each round re-seeds (highest remaining seed plays the lowest).
Platform tiebreakers such as head-to-head are not modeled; points for is the
usual fallback and is applied everywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class Game:
    week: int
    home: int  # index into SeasonInput.teams
    away: int
    home_score: float | None = None  # None = not yet played
    away_score: float | None = None


@dataclass
class SeasonInput:
    teams: list[str]  # stable ids, e.g. owner names or team-season keys
    games: list[Game]  # regular season only
    reg_weeks: int
    playoff_teams: int
    divisions: list[int] = field(default_factory=list)  # division index per team; [] = none
    division_winners_first: bool = False


@dataclass
class Priors:
    cv_week: float = 0.21  # sigma / league mean
    cv_talent: float = 0.075  # tau / league mean
    league_mean: float = 100.0  # used only before any game is played


@dataclass
class Odds:
    playoff: np.ndarray
    bye: np.ndarray
    title: np.ndarray
    wins: np.ndarray  # expected final wins
    seed: np.ndarray  # expected seed among all teams


def byes_for(playoff_teams: int) -> int:
    """Teams that skip round one so the remaining field is a power of two."""
    if playoff_teams < 2:
        return 0
    pow2 = 1 << (playoff_teams.bit_length() - 1)
    games = playoff_teams - pow2 if playoff_teams != pow2 else playoff_teams // 2
    return playoff_teams - 2 * games


def through_week(season: SeasonInput, week: int) -> SeasonInput:
    """The same season as it looked after `week`: later results are hidden."""
    games = [
        Game(g.week, g.home, g.away, g.home_score, g.away_score) if g.week <= week
        else Game(g.week, g.home, g.away)
        for g in season.games
    ]
    return SeasonInput(season.teams, games, season.reg_weeks, season.playoff_teams,
                       season.divisions, season.division_winners_first)


def posterior(season: SeasonInput, priors: Priors) -> tuple[np.ndarray, np.ndarray, float]:
    """Posterior mean and sd of each team's true level, and the weekly sigma."""
    n_teams = len(season.teams)
    total = np.zeros(n_teams)
    count = np.zeros(n_teams)
    for g in season.games:
        if g.home_score is None:
            continue
        total[g.home] += g.home_score
        total[g.away] += g.away_score
        count[g.home] += 1
        count[g.away] += 1
    m = float(total.sum() / count.sum()) if count.sum() else float(priors.league_mean)
    sigma = priors.cv_week * m
    tau = priors.cv_talent * m
    xbar = np.divide(total, count, out=np.full(n_teams, m), where=count > 0)
    precision = count / sigma**2 + 1 / tau**2
    mean = (count * xbar / sigma**2 + m / tau**2) / precision
    return mean, np.sqrt(1 / precision), sigma


def simulate(season: SeasonInput, priors: Priors, n_sims: int = 10_000, seed: int = 7,
             seeds: list[int] | None = None) -> Odds:
    """Simulate the unplayed part of the regular season and the full bracket.

    Pass `seeds` (team indices, best seed first) once the real playoff field is
    known: standings are then taken as given and only the bracket is simulated.
    That matters because platforms break ties head-to-head, which this model
    does not, so re-deriving a finished table can seed a team the league didn't.
    """
    rng = np.random.default_rng(seed)
    n = len(season.teams)
    mean, sd, sigma = posterior(season, priors)
    mu = mean + sd * rng.standard_normal((n_sims, n))  # one true level per sim

    wins = np.zeros((n_sims, n))
    pf = np.zeros((n_sims, n))
    for g in season.games:
        if g.home_score is not None:
            hs = np.full(n_sims, g.home_score)
            as_ = np.full(n_sims, g.away_score)
        else:
            hs = mu[:, g.home] + sigma * rng.standard_normal(n_sims)
            as_ = mu[:, g.away] + sigma * rng.standard_normal(n_sims)
        pf[:, g.home] += hs
        pf[:, g.away] += as_
        wins[:, g.home] += (hs > as_) + 0.5 * (hs == as_)
        wins[:, g.away] += (as_ > hs) + 0.5 * (hs == as_)

    # Rank key: wins first, points for as the tiebreak (PF < 1e5 always).
    key = wins * 1e5 + pf
    if season.division_winners_first and season.divisions:
        div = np.asarray(season.divisions)
        is_winner = np.zeros_like(key, dtype=bool)
        for d in np.unique(div):
            members = np.flatnonzero(div == d)
            best = members[np.argmax(key[:, members], axis=1)]
            is_winner[np.arange(n_sims), best] = True
        key = key + is_winner * 1e9
    order = np.argsort(-key, axis=1)  # order[s, r] = team seeded r+1
    if seeds is not None:
        rest = [i for i in range(n) if i not in seeds]
        order = np.tile(np.array(list(seeds) + rest), (n_sims, 1))
    seed_of = np.empty_like(order)
    seed_of[np.arange(n_sims)[:, None], order] = np.arange(n)

    p = min(season.playoff_teams, n)
    champion = _bracket(order[:, :p], mu, sigma, rng)
    return Odds(
        playoff=(seed_of < p).mean(axis=0),
        bye=(seed_of < byes_for(p)).mean(axis=0) if byes_for(p) else np.zeros(n),
        title=np.bincount(champion, minlength=n) / n_sims,
        wins=wins.mean(axis=0),
        seed=seed_of.mean(axis=0) + 1,
    )


def _bracket(seeded: np.ndarray, mu: np.ndarray, sigma: float, rng) -> np.ndarray:
    """Re-seeding single elimination. `seeded[s]` lists teams by seed."""
    n_sims, alive = seeded.shape
    if alive == 0:
        return np.zeros(n_sims, dtype=int)
    rows = np.arange(n_sims)[:, None]
    seeds = np.tile(np.arange(alive), (n_sims, 1))  # seed numbers still alive, sorted
    while seeds.shape[1] > 1:
        m = seeds.shape[1]
        byes = byes_for(m)
        games = (m - byes) // 2
        hi = seeds[:, byes:byes + games]
        lo = seeds[:, m - 1:m - 1 - games:-1] if games else seeds[:, :0]
        t_hi = seeded[rows, hi]
        t_lo = seeded[rows, lo]
        s_hi = mu[rows, t_hi] + sigma * rng.standard_normal(t_hi.shape)
        s_lo = mu[rows, t_lo] + sigma * rng.standard_normal(t_lo.shape)
        winners = np.where(s_hi >= s_lo, hi, lo)
        seeds = np.sort(np.concatenate([seeds[:, :byes], winners], axis=1), axis=1)
    return seeded[np.arange(n_sims), seeds[:, 0]]


def fit_priors(seasons: list[SeasonInput]) -> Priors:
    """Week-to-week and between-team spread, as fractions of the league mean.

    Within-team variance is pooled across teams and seasons. Between-team
    talent variance is the variance of team season means minus the part that
    is just sampling noise (method of moments), floored so it stays positive.
    """
    within, between, means = [], [], []
    for season in seasons:
        scores: dict[int, list[float]] = {}
        for g in season.games:
            if g.home_score is None:
                continue
            scores.setdefault(g.home, []).append(g.home_score)
            scores.setdefault(g.away, []).append(g.away_score)
        if len(scores) < 2:
            continue
        league_mean = np.mean([s for v in scores.values() for s in v])
        team_means = np.array([np.mean(v) for v in scores.values()])
        team_vars = np.array([np.var(v, ddof=1) for v in scores.values() if len(v) > 1])
        n_games = np.mean([len(v) for v in scores.values()])
        w = team_vars.mean()
        b = max(team_means.var(ddof=1) - w / n_games, 1e-6)
        within.append(np.sqrt(w) / league_mean)
        between.append(np.sqrt(b) / league_mean)
        means.append(league_mean)
    if not within:
        return Priors()
    return Priors(cv_week=float(np.mean(within)), cv_talent=float(np.mean(between)),
                  league_mean=float(np.mean(means)))


def odds_by_week(season: SeasonInput, priors: Priors, n_sims: int = 10_000) -> list[Odds]:
    """Odds before week 1 (index 0) and after every regular-season week."""
    return [simulate(through_week(season, w), priors, n_sims, seed=7 + w)
            for w in range(season.reg_weeks + 1)]
