from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from . import league_config, stats
from .models import League, Owner, RuleSection, Season


def active_league() -> League:
    try:
        return League.objects.get(slug=settings.ACTIVE_LEAGUE)
    except League.DoesNotExist as exc:
        raise Http404(
            f"League '{settings.ACTIVE_LEAGUE}' is not seeded. "
            "Run `manage.py refresh_espn && manage.py seed_from_json`."
        ) from exc


def _chrome(league: League) -> dict:
    """Shared context: the champion banner strip and league totals."""
    banners = (
        league.seasons.filter(is_complete=True, champion__isnull=False)
        .select_related("champion")
        .order_by("-year")
    )
    return {
        "league": league,
        "banners": banners,
        # Leagues without real divisions shouldn't carry a column that is
        # always zero -- many leagues run a single table.
        "has_divisions": bool(stats._division_winners(league)),
        "totals": stats.league_totals(league.pk),
        "current_season": league.seasons.filter(year=league.current_season).first(),
    }


def home(request):
    league = active_league()
    ctx = _chrome(league)
    latest = league.seasons.filter(is_complete=True).first()

    dynasty = stats.all_time_records(league, active_only=True)
    ctx.update(
        {
            "latest": latest,
            "latest_standings": stats.season_standings(latest)[:5] if latest else [],
            "leaderboard": dynasty[:5],
            "records": stats.game_records(league, limit=3),
            "seasons": league.seasons.filter(is_complete=True).select_related(
                "champion", "runner_up", "last_place"
            ),
        }
    )
    return render(request, "leagues/home.html", ctx)


def managers(request):
    league = active_league()
    ctx = _chrome(league)
    records = {r.owner.pk: r for r in stats.all_time_records(league)}

    active = league.owners.filter(is_manager=True, is_active=True)
    cards = []
    for owner in active:
        profile = stats.owner_profile(league, owner)
        # A manager whose first season is still in progress has no completed
        # record. Hand the card an empty one rather than None, so the template
        # renders "first season" instead of a grid of blanks.
        cards.append(
            {
                "owner": owner,
                "record": records.get(owner.pk) or stats.OwnerRecord(owner=owner),
                "profile": profile,
            }
        )
    cards.sort(key=lambda c: (-c["record"].titles, c["owner"].name.lower()))

    ctx.update(
        {
            "cards": cards,
            "divisions": stats.divisions(ctx["current_season"]) if ctx["current_season"] else [],
            "alumni": sorted(
                [
                    {"owner": r.owner, "record": r}
                    for r in stats.all_time_records(league)
                    if not r.owner.is_active
                ],
                key=lambda a: -a["record"].seasons,
            ),
        }
    )
    return render(request, "leagues/managers.html", ctx)


def manager_detail(request, pk: int):
    league = active_league()
    owner = get_object_or_404(Owner, pk=pk, league=league)
    ctx = _chrome(league)
    profile = stats.owner_profile(league, owner)
    h2h = stats.head_to_head(league)
    ctx.update(
        {
            "owner": owner,
            "record": profile["record"],
            "team_seasons": profile["seasons"],
            "top_game": profile["top_game"],
            "h2h_row": next((r for r in h2h["rows"] if r["owner"].pk == owner.pk), None),
            "rival": stats.rival_of(league, owner, league_config.load(league.slug)),
            "recaps": owner.recaps.select_related("season").order_by("-season__year"),
        }
    )
    return render(request, "leagues/manager_detail.html", ctx)


def records(request, scope: str = "active"):
    league = active_league()
    ctx = _chrome(league)
    scope = scope if scope in ("active", "all") else "active"
    ctx.update(
        {
            "scope": scope,
            "rows": stats.all_time_records(league, active_only=(scope == "active")),
            "game_records": stats.game_records(league, limit=10),
        }
    )
    return render(request, "leagues/records.html", ctx)


def standings(request, scope: str = "active"):
    league = active_league()
    ctx = _chrome(league)
    scope = scope if scope in ("active", "all") else "active"
    ctx.update(
        {
            "scope": scope,
            "h2h": stats.head_to_head(league, active_only=(scope == "active")),
            "divisions": stats.divisions(ctx["current_season"]) if ctx["current_season"] else [],
        }
    )
    return render(request, "leagues/standings.html", ctx)


def seasons(request):
    league = active_league()
    ctx = _chrome(league)
    ctx["seasons"] = league.seasons.filter(is_complete=True).select_related(
        "champion", "runner_up", "last_place", "best_regular_season"
    )
    ctx["all_seasons"] = league.seasons.select_related("champion").order_by("-year")
    return render(request, "leagues/seasons.html", ctx)


def season_detail(request, year: int):
    league = active_league()
    season = get_object_or_404(Season, league=league, year=year)
    ctx = _chrome(league)
    standings = stats.season_standings(season)
    roster_week = stats.attach_final_lineups(season, standings)
    ctx.update(
        {
            "season": season,
            "standings": standings,
            # A drafted-but-unplayed season has a field, not a table. Templates
            # use this to drop the rank column rather than numbering the roster.
            "has_played": any(t.wins or t.losses or t.ties for t in standings),
            "roster_week": roster_week,
            "roster_has_points": stats.final_roster_has_points(season),
            "roster_has_projections": stats.final_roster_has_projections(season),
            "divisions": stats.divisions(season),
            "extremes": stats.season_extremes(season),
            "awards": season.awards.select_related("recipient"),
            "recap": season.recaps.filter(owner__isnull=True).first(),
            "team_recaps": season.recaps.filter(owner__isnull=False).select_related("owner"),
            "bracket": stats.playoff_bracket(season),
            "all_seasons": league.seasons.select_related("champion").order_by("-year"),
            "prev": league.seasons.filter(year__lt=year).order_by("-year").first(),
            "next": league.seasons.filter(year__gt=year).order_by("year").first(),
        }
    )
    return render(request, "leagues/season_detail.html", ctx)


def draft(request, year: int):
    league = active_league()
    season = get_object_or_404(Season, league=league, year=year)
    ctx = _chrome(league)
    ctx.update(
        {
            "season": season,
            "board": stats.draft_board(season),
            "prev": league.seasons.filter(year__lt=year).order_by("-year").first(),
            "next": league.seasons.filter(year__gt=year).order_by("year").first(),
            "all_seasons": league.seasons.select_related("champion").order_by("-year"),
        }
    )
    return render(request, "leagues/draft.html", ctx)


def drafts(request):
    league = active_league()
    ctx = _chrome(league)
    ctx.update(
        {
            "review": stats.draft_review(league.pk),
            "boards": league.seasons.exclude(draft_rounds=0).order_by("-year"),
        }
    )
    return render(request, "leagues/drafts.html", ctx)


def season_odds(request, year: int):
    league = active_league()
    season = get_object_or_404(Season, league=league, year=year)
    ctx = _chrome(league)
    complete = league.seasons.filter(is_complete=True)
    ctx.update(
        {
            "season": season,
            "odds": stats.season_odds(season),
            "luck": stats.season_luck(season),
            "prev": complete.filter(year__lt=year).order_by("-year").first(),
            "next": complete.filter(year__gt=year).order_by("year").first(),
        }
    )
    return render(request, "leagues/season_odds.html", ctx)


def models(request):
    league = active_league()
    ctx = _chrome(league)
    ctx.update(
        {
            "calibration": stats.model_calibration(league.pk),
            "luck": stats.luck_leaderboard(league),
            "draft": stats.draft_tendencies(league),
            "backtest": stats.projection_backtest(),
            "gameday": stats.gameday_rules(),
            "latest": league.seasons.filter(is_complete=True).order_by("-year").first(),
        }
    )
    return render(request, "leagues/models.html", ctx)


def recaps(request, year: int | None = None):
    league = active_league()
    ctx = _chrome(league)
    season = (
        league.seasons.filter(year=year).first()
        if year
        else league.seasons.filter(is_complete=True).first()
    )
    ctx.update(
        {
            "season": season,
            "season_recap": season.recaps.filter(owner__isnull=True).first() if season else None,
            "team_recaps": stats.team_recaps_by_finish(season) if season else [],
            "all_seasons": league.seasons.filter(is_complete=True),
        }
    )
    return render(request, "leagues/recaps.html", ctx)


def rivalries(request, a: int | None = None, b: int | None = None):
    league = active_league()
    ctx = _chrome(league)
    ctx["rivalry_week"] = stats.rivalry_week(league, league_config.load(league.slug))
    h2h = stats.head_to_head(league)

    # Both selects default to a blank option. A submit with either side blank
    # is a no-op rather than an error -- the page just sits there waiting.
    # Query-string submits redirect to the path form so the URL is exportable.
    # Only whole numbers get through: anything else would fail to reverse and
    # turn a typo'd URL into a server error.
    qa, qb = request.GET.get("a", ""), request.GET.get("b", "")
    if a is None and b is None and qa.isdigit() and qb.isdigit():
        return redirect("leagues:rivalry_detail", a=int(qa), b=int(qb))
    a_pk, b_pk = (str(a) if a else None), (str(b) if b else None)
    detail, error = None, ""
    if a_pk and b_pk:
        if a_pk == b_pk:
            error = "Pick two different managers."
        else:
            a = get_object_or_404(Owner, pk=a_pk, league=league)
            b = get_object_or_404(Owner, pk=b_pk, league=league)
            detail = stats.rivalry(league, a, b)
            if not detail["games"]:
                error = f"{a.name} and {b.name} have never played each other."
                detail = None

    # Closest long-running matchups make the best "rivalry" candidates.
    candidates = []
    seen = set()
    for row in h2h["rows"]:
        for cell in row["cells"]:
            if cell["self"] or not cell["played"]:
                continue
            key = frozenset((row["owner"].pk, cell["opponent"].pk))
            if key in seen or cell["played"] < 6:
                continue
            seen.add(key)
            candidates.append(
                {
                    "a": row["owner"],
                    "b": cell["opponent"],
                    "played": cell["played"],
                    "label": cell["label"],
                    "balance": abs(50 - (cell["pct"] or 50)),
                }
            )
    candidates.sort(key=lambda c: (c["balance"], -c["played"]))

    ctx.update(
        {
            "owners": h2h["owners"],
            "detail": detail,
            "compare_error": error,
            "candidates": candidates[:8],
        }
    )
    return render(request, "leagues/rivalries.html", ctx)


def rules(request):
    league = active_league()
    ctx = _chrome(league)
    ctx["sections"] = RuleSection.objects.filter(league=league)
    return render(request, "leagues/rules.html", ctx)
