import unittest

from analytics.draft import (
    Pick,
    busts,
    draft_vs_finish,
    positional_finish,
    round_summary,
    slot_summary,
    steals,
    tag_draft_order,
)


def pick(overall, rnd, player, pos, points, finish, year=2024, team="A"):
    return Pick(year=year, team=team, round=rnd, overall=overall, player=player,
                position=pos, points=points, finish=finish, team_count=2)


class PositionalFinishTests(unittest.TestCase):
    def test_ranks_within_each_position(self):
        ranks = positional_finish({"qb1": ("QB", 300), "qb2": ("QB", 350), "rb1": ("RB", 100)})
        self.assertEqual(ranks, {"qb2": 1, "qb1": 2, "rb1": 1})


class DraftOrderTests(unittest.TestCase):
    def test_taken_counts_by_position_and_year(self):
        picks = [pick(3, 2, "c", "RB", 0, None), pick(1, 1, "a", "RB", 0, None),
                 pick(2, 1, "b", "WR", 0, None), pick(1, 1, "d", "RB", 0, None, year=2025)]
        tag_draft_order(picks)
        self.assertEqual([p.taken for p in picks], [2, 1, 1, 1])

    def test_starter_level_cutoff_scales_with_league_size(self):
        # Two teams: top 2 QB, top 4 RB.
        self.assertTrue(pick(1, 1, "q", "QB", 0, 2).hit)
        self.assertFalse(pick(1, 1, "q", "QB", 0, 3).hit)
        self.assertTrue(pick(1, 1, "r", "RB", 0, 4).hit)
        self.assertFalse(pick(1, 1, "never", "RB", 0, None).hit)


class ValueTests(unittest.TestCase):
    def setUp(self):
        self.picks = [
            pick(1, 1, "early bust", "RB", 10, 30),
            pick(2, 1, "early hit", "RB", 170, 2),
            pick(3, 2, "unrostered", "WR", 0, None),
            pick(4, 2, "solid", "WR", 120, 2),
            pick(5, 3, "late steal", "RB", 200, 1),
            pick(6, 3, "kicker", "K", 150, 1),
        ]
        tag_draft_order(self.picks)

    def test_steals_rank_by_climb_and_skip_kickers(self):
        names = [p.player for p in steals(self.picks)]
        self.assertEqual(names[0], "late steal")  # taken RB3, finished RB1
        self.assertNotIn("kicker", names)

    def test_busts_put_unrostered_picks_last_and_respect_rounds(self):
        names = [p.player for p in busts(self.picks, rounds=2)]
        self.assertEqual(names[:2], ["unrostered", "early bust"])
        self.assertNotIn("late steal", names)

    def test_round_summary(self):
        rows = round_summary(self.picks)
        self.assertEqual([r["round"] for r in rows], [1, 2, 3])
        self.assertEqual(rows[0]["median_points"], 90)
        self.assertEqual(rows[0]["hit_pct"], 50)
        self.assertEqual((rows[0]["top_position"], rows[0]["top_position_pct"]), ("RB", 100))


class SeasonOutcomeTests(unittest.TestCase):
    def test_slot_summary_and_correlation_sign(self):
        rows = [(1, 0.7, True, True), (2, 0.5, True, False), (3, 0.3, False, False)] * 3
        result = slot_summary(rows)
        self.assertEqual([s["slot"] for s in result["slots"]], [1, 2, 3])
        self.assertEqual(result["slots"][0]["titles"], 3)
        self.assertLess(result["r"], 0)  # earlier slots won more
        self.assertIsNone(slot_summary(rows[:2]))

    def test_best_draft_each_year(self):
        teams = [(2024, "A", 900, 1, True, True), (2024, "B", 800, 2, True, False),
                 (2025, "A", 700, 2, True, False), (2025, "B", 750, 1, True, False)]
        result = draft_vs_finish(teams)
        self.assertEqual([(b["year"], b["team"]) for b in result["best"]], [(2024, "A"), (2025, "B")])
        self.assertEqual((result["best_made"], result["best_titles"], result["seasons"]), (2, 1, 2))
        self.assertGreater(result["r"], 0)  # better draft rank went with a better finish


if __name__ == "__main__":
    unittest.main()
