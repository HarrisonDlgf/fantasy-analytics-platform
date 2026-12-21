"""Alias for `refresh_league`, kept so existing muscle memory still works."""

from .refresh_league import Command as RefreshLeague


class Command(RefreshLeague):
    help = "Deprecated alias for refresh_league."
