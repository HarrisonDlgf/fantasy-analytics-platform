import unittest

from analytics.gameday import WeatherHour, rules, status_flag, swap_suggestions, weather_flags


def window(**kw):
    return [WeatherHour(**kw) for _ in range(4)]


class WeatherTests(unittest.TestCase):
    def test_clear_day_and_domes_raise_nothing(self):
        self.assertEqual(weather_flags(window(precip_in=0.0, wind_mph=8)), [])
        self.assertEqual(weather_flags(window(precip_in=0.5, wind_mph=30), indoor=True), [])

    def test_downpour_by_rate_or_total(self):
        burst = [WeatherHour(precip_in=0.12)] + window()[:3]
        self.assertTrue(weather_flags(burst)[0].startswith("heavy rain"))
        steady = window(precip_in=0.07)  # 0.28 in over the game
        self.assertTrue(weather_flags(steady)[0].startswith("heavy rain"))

    def test_likely_rain_below_the_amounts(self):
        self.assertEqual(weather_flags(window(precip_chance=70)), ["rain likely: 70% chance"])

    def test_snow_uses_the_same_rule(self):
        self.assertTrue(weather_flags(window(precip_in=0.08, snow_in=0.6))[0].startswith("heavy snow"))

    def test_wind_cold_and_order(self):
        flags = weather_flags(window(precip_in=0.1, wind_mph=12, gust_mph=27, temp_f=15))
        self.assertEqual([f.split(":")[0] for f in flags], ["heavy rain", "wind", "cold"])


class StatusTests(unittest.TestCase):
    def test_statuses(self):
        self.assertEqual(status_flag("OUT"), "bench")
        self.assertEqual(status_flag("INJURY_RESERVE"), "bench")
        self.assertEqual(status_flag(None, on_bye=True), "bench")
        self.assertEqual(status_flag("QUESTIONABLE"), "watch")
        self.assertIsNone(status_flag("ACTIVE"))


class SwapTests(unittest.TestCase):
    def test_out_starter_is_replaced_before_an_upgrade(self):
        starters = [{"name": "Hurt RB", "slot": "RB", "projected": 15, "injury_status": "OUT"},
                    {"name": "Slow RB", "slot": "RB", "projected": 8},
                    {"name": "Good WR", "slot": "WR", "projected": 14}]
        bench = [{"name": "Bench RB", "eligible": {"RB", "FLEX"}, "projected": 10},
                 {"name": "Bench WR", "eligible": {"WR"}, "projected": 15},
                 {"name": "Hurt bench", "eligible": {"RB"}, "projected": 20, "injury_status": "OUT"}]
        swaps = {b["name"]: s["name"] for b, s in swap_suggestions(starters, bench)}
        self.assertEqual(swaps, {"Bench RB": "Hurt RB"})  # WR gain of 1 is under the margin

    def test_rules_are_exposed_for_display(self):
        r = rules()
        self.assertEqual((r["wind"], r["gust"], r["rain_total"]), (15, 25, 0.25))
        self.assertIn("Injury Reserve", r["bench_statuses"])


if __name__ == "__main__":
    unittest.main()
