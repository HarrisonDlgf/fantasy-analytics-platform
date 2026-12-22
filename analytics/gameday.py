"""Gameday checks: the rules for flagging a starter before lineups lock.

Run during the season against live data -- an hourly forecast at each outdoor
stadium (Open-Meteo) and each player's injury status and bye. The website never
calls an outside service, so it can't run these; the Models page shows the
thresholds straight from this module instead.

Weather is judged over the game window: the kickoff hour plus the three hours
after it. Rain comes first because it does the most damage -- the worst weather
game of the 2026 season was a 16-0 downpour, not a windy one. Domes are skipped.
"""

from __future__ import annotations

from dataclasses import dataclass

GAME_WINDOW_HOURS = 4  # kickoff hour + 3

# Precipitation is rain and melted snow together, in inches, so one rule covers
# both; the flag says "snow" when snow is falling.
RAIN_RATE_IN_PER_HR = 0.10   # any single hour at or above this
RAIN_TOTAL_IN = 0.25         # or this much over the whole window
RAIN_CHANCE_PCT = 60         # or this chance of steady precipitation in any hour
WIND_MPH = 15                # sustained, any hour
GUST_MPH = 25
COLD_F = 20                  # kickoff temperature at or below

# Injury statuses that mean "don't start him", and the one that means "check
# the news before lock". Names follow ESPN's injuryStatus field.
BENCH_STATUSES = ("OUT", "INJURY_RESERVE", "DOUBTFUL", "SUSPENSION")
WATCH_STATUSES = ("QUESTIONABLE",)
SWAP_MARGIN = 1.5  # projected points a healthy bench player must beat a starter by


@dataclass
class WeatherHour:
    temp_f: float = 60.0
    precip_in: float = 0.0
    precip_chance: float = 0.0
    snow_in: float = 0.0
    wind_mph: float = 0.0
    gust_mph: float = 0.0


def weather_flags(window: list[WeatherHour], indoor: bool = False) -> list[str]:
    """Plain-language reasons a game's weather should worry you, worst first."""
    if indoor or not window:
        return []
    flags = []
    peak = max(h.precip_in for h in window)
    total = sum(h.precip_in for h in window)
    chance = max(h.precip_chance for h in window)
    kind = "snow" if sum(h.snow_in for h in window) > 0 else "rain"
    if peak >= RAIN_RATE_IN_PER_HR or total >= RAIN_TOTAL_IN:
        flags.append(f"heavy {kind}: {total:.2f} in over the game, up to {peak:.2f} in/hr")
    elif chance >= RAIN_CHANCE_PCT:
        flags.append(f"{kind} likely: {chance:.0f}% chance")
    wind = max(h.wind_mph for h in window)
    gust = max(h.gust_mph for h in window)
    if wind >= WIND_MPH or gust >= GUST_MPH:
        flags.append(f"wind: {wind:.0f} mph, gusts {gust:.0f}")
    if window[0].temp_f <= COLD_F:
        flags.append(f"cold: {window[0].temp_f:.0f}°F at kickoff")
    return flags


def status_flag(injury_status: str | None, on_bye: bool = False) -> str | None:
    """'bench' if a starter shouldn't play, 'watch' if he needs a news check."""
    if on_bye or (injury_status or "").upper() in BENCH_STATUSES:
        return "bench"
    if (injury_status or "").upper() in WATCH_STATUSES:
        return "watch"
    return None


def swap_suggestions(starters: list[dict], bench: list[dict]) -> list[tuple[dict, dict]]:
    """Healthy bench players who should replace a starter.

    Each player is a dict with `name`, `slot` (starters) or `eligible` (a set
    of slots, bench), `projected`, `injury_status` and `on_bye`. A bench player
    qualifies for a starter's slot when the starter is flagged 'bench', or when
    the bench player projects at least SWAP_MARGIN more. Each bench player is
    suggested once, for the starter he beats by the most.
    """
    out, used = [], set()
    for b in sorted(bench, key=lambda p: -(p.get("projected") or 0)):
        if status_flag(b.get("injury_status"), b.get("on_bye")) == "bench":
            continue
        best, best_key = None, None
        for s in starters:
            if s["name"] in used or s["slot"] not in b.get("eligible", ()):
                continue
            gain = (b.get("projected") or 0) - (s.get("projected") or 0)
            must = status_flag(s.get("injury_status"), s.get("on_bye")) == "bench"
            if not (must or gain >= SWAP_MARGIN):
                continue
            key = (must, gain)  # a starter who can't play comes before a mere upgrade
            if best_key is None or key > best_key:
                best, best_key = s, key
        if best is not None:
            used.add(best["name"])
            out.append((b, best))
    return out


def rules() -> dict:
    """The thresholds above, for display."""
    return {
        "window_hours": GAME_WINDOW_HOURS,
        "rain_rate": RAIN_RATE_IN_PER_HR,
        "rain_total": RAIN_TOTAL_IN,
        "rain_chance": RAIN_CHANCE_PCT,
        "wind": WIND_MPH,
        "gust": GUST_MPH,
        "cold": COLD_F,
        "bench_statuses": [s.replace("_", " ").title() for s in BENCH_STATUSES],
        "watch_statuses": [s.title() for s in WATCH_STATUSES],
        "swap_margin": SWAP_MARGIN,
    }
