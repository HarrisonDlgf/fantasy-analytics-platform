from django.urls import path

from . import views

app_name = "leagues"

# Every variant of a page has its own path rather than a query string, so the
# whole site can be exported as static files (a static host can't route `?x=y`).
urlpatterns = [
    path("", views.home, name="home"),
    path("managers/", views.managers, name="managers"),
    path("managers/<int:pk>/", views.manager_detail, name="manager_detail"),
    path("records/", views.records, name="records"),
    path("records/<slug:scope>/", views.records, name="records_scoped"),
    path("standings/", views.standings, name="standings"),
    path("standings/<slug:scope>/", views.standings, name="standings_scoped"),
    path("seasons/", views.seasons, name="seasons"),
    path("seasons/<int:year>/", views.season_detail, name="season_detail"),
    path("seasons/<int:year>/draft/", views.draft, name="draft"),
    path("drafts/", views.drafts, name="drafts"),
    path("seasons/<int:year>/odds/", views.season_odds, name="season_odds"),
    path("recaps/", views.recaps, name="recaps"),
    path("recaps/<int:year>/", views.recaps, name="recaps_year"),
    path("rivalries/", views.rivalries, name="rivalries"),
    path("rivalries/<int:a>/<int:b>/", views.rivalries, name="rivalry_detail"),
    path("rules/", views.rules, name="rules"),
    path("models/", views.models, name="models"),
]
