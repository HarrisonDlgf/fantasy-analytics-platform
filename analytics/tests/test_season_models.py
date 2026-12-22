"""Tests for the season simulator and the luck measures (stdlib unittest + NumPy)."""

import unittest

import numpy as np

from analytics import luck, season_sim as sim


def round_robin(n_teams: int, weeks: int, score=lambda w, t: 100.0):
    games = []
    teams = list(range(n_teams))
    for w in range(1, weeks + 1):
        rot = teams[:1] + teams[1:][-(w - 1) % (n_teams - 1):] + teams[1:][: -(w - 1) % (n_teams - 1) or None]
        for i in range(n_teams // 2):
            h, a = rot[i], rot[-1 - i]
            games.append(sim.Game(w, h, a, score(w, h), score(w, a)))
    return games


class BracketShapeTests(unittest.TestCase):
    def test_byes(self):
        self.assertEqual([sim.byes_for(n) for n in (2, 4, 6, 7, 8, 3, 5)], [0, 0, 2, 1, 0, 1, 3])


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        # Team strength rises with its index, so later teams should rank higher.
        self.season = sim.SeasonInput(
            teams=[str(i) for i in range(8)],
            games=round_robin(8, 7, lambda w, t: 80.0 + 5 * t + (w * 7 + t * 3) % 11),
            reg_weeks=7, playoff_teams=4,
        )
        self.priors = sim.Priors(cv_week=0.2, cv_talent=0.08, league_mean=100)

    def test_probabilities_add_up(self):
        odds = sim.simulate(sim.through_week(self.season, 3), self.priors, n_sims=4000)
        self.assertAlmostEqual(odds.title.sum(), 1.0, places=6)
        self.assertAlmostEqual(odds.playoff.sum(), 4.0, places=6)
        self.assertTrue(np.all(odds.title <= odds.playoff + 1e-9))

    def test_preseason_is_uniform(self):
        odds = sim.simulate(sim.through_week(self.season, 0), self.priors, n_sims=20000)
        np.testing.assert_allclose(odds.playoff, 0.5, atol=0.03)

    def test_hidden_weeks_do_not_leak(self):
        """Odds after week 3 must not change when weeks 4+ are rewritten."""
        altered = sim.SeasonInput(self.season.teams, [
            sim.Game(g.week, g.home, g.away, g.home_score, g.away_score) if g.week <= 3
            else sim.Game(g.week, g.home, g.away, 0.0, 500.0) for g in self.season.games
        ], 7, 4)
        a = sim.simulate(sim.through_week(self.season, 3), self.priors, n_sims=3000, seed=1)
        b = sim.simulate(sim.through_week(altered, 3), self.priors, n_sims=3000, seed=1)
        np.testing.assert_array_equal(a.playoff, b.playoff)
        np.testing.assert_array_equal(a.title, b.title)

    def test_finished_season_with_real_seeds_is_certain(self):
        odds = sim.simulate(self.season, self.priors, n_sims=2000, seeds=[7, 6, 5, 4])
        np.testing.assert_array_equal(odds.playoff, [0, 0, 0, 0, 1, 1, 1, 1])

    def test_better_teams_rank_higher_midseason(self):
        odds = sim.simulate(sim.through_week(self.season, 4), self.priors, n_sims=5000)
        self.assertGreater(odds.playoff[7], odds.playoff[0])

    def test_fit_priors_recovers_spreads(self):
        rng = np.random.default_rng(0)
        talent = rng.normal(100, 8, size=10)
        seasons = []
        for _ in range(6):
            games = round_robin(10, 9, lambda w, t: float(talent[t] + rng.normal(0, 20)))
            seasons.append(sim.SeasonInput([str(i) for i in range(10)], games, 9, 4))
        pri = sim.fit_priors(seasons)
        self.assertAlmostEqual(pri.cv_week, 0.20, delta=0.02)
        self.assertAlmostEqual(pri.cv_talent, 0.08, delta=0.04)


class LuckTests(unittest.TestCase):
    def test_all_play_and_schedule_swap(self):
        # Week 1: A 100 beats B 90, C 80 beats D 70.  Week 2: A 60 loses to C 95, B 85 beats D 75.
        weeks = [[("A", "B", 100, 90), ("C", "D", 80, 70)],
                 [("A", "C", 60, 95), ("B", "D", 85, 75)]]
        rows = {r.team: r for r in luck.season_luck(weeks)}
        # A outscored all 3 in week 1 and nobody in week 2.
        self.assertAlmostEqual(rows["A"].expected_wins, 1.0, places=2)
        self.assertEqual(rows["A"].wins, 1.0)
        # D lost both games but outscored A in week 2: 1/3 expected win, so luck is -0.33.
        self.assertAlmostEqual(rows["D"].expected_wins, 0.33, places=2)
        self.assertAlmostEqual(rows["D"].luck, -0.33, places=2)
        # Own schedule first. On B's schedule A meets B in week 1 (the game B
        # would have played against A) and D in week 2: beats B, loses 60-75.
        self.assertEqual(rows["A"].schedule_wins[0], 1.0)
        self.assertEqual(rows["A"].schedule_wins[1], 1.0)
        # On C's schedule A meets D (wk 1, wins) and C (wk 2, loses): also 1.
        self.assertEqual(rows["A"].schedule_wins[2], 1.0)
        self.assertEqual(len(rows["A"].schedule_wins), 4)


if __name__ == "__main__":
    unittest.main()
