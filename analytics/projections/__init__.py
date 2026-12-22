"""Projection backtest: usage models vs. the market, scored out of season.

    python -m analytics.projections.fetch_sleeper --seasons 2024 2025
    python -m analytics.projections.backtest --data data/sleeper-cache --seasons 2024 2025

`features` turns weekly stat lines into one row per player per cutoff week,
`models` holds the candidate forecasters, and `backtest` scores them with
leave-one-season-out cross-validation.
"""
