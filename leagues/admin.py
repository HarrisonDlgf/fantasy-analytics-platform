from django.contrib import admin
from django.utils.html import format_html

from .models import Award, League, Matchup, Owner, Recap, RuleSection, Season, TeamSeason


@admin.register(Owner)
class OwnerAdmin(admin.ModelAdmin):
    """The main editable surface: real names, photos, bios, taglines."""

    list_display = ("name", "display_name", "is_active", "is_manager", "current_team_name", "alias_list")
    list_filter = ("league", "is_active", "is_manager")
    search_fields = ("real_name", "display_name", "aliases")
    readonly_fields = ("uid", "aliases", "avatar_preview")
    fieldsets = (
        ("Identity", {
            "fields": ("league", "real_name", "tagline", "display_name", "uid", "aliases"),
            "description": "Handles merge automatically by platform id. Edit the real name here — "
                           "re-seeding will not overwrite it.",
        }),
        ("Profile", {"fields": ("avatar", "avatar_url", "avatar_preview", "bio")}),
        ("Status", {"fields": ("is_manager", "is_active", "current_team_name", "current_division")}),
    )

    @admin.display(description="Handles")
    def alias_list(self, obj):
        return ", ".join(obj.aliases or [])

    @admin.display(description="Preview")
    def avatar_preview(self, obj):
        src = obj.avatar_src
        if not src:
            return "—"
        return format_html('<img src="{}" style="height:64px;border-radius:50%">', src)


class AwardInline(admin.TabularInline):
    model = Award
    extra = 1
    fields = ("sort_order", "category", "recipient", "detail", "is_quote", "is_ai_suggested")


class RecapInline(admin.StackedInline):
    model = Recap
    extra = 0
    fields = ("owner", "headline", "body_markdown", "is_ai_generated")


@admin.register(Season)
class SeasonAdmin(admin.ModelAdmin):
    list_display = ("year", "league", "champion", "runner_up", "last_place", "is_complete")
    list_filter = ("league", "is_complete")
    autocomplete_fields = ("champion", "runner_up", "last_place", "best_regular_season")
    inlines = [AwardInline, RecapInline]


@admin.register(Recap)
class RecapAdmin(admin.ModelAdmin):
    list_display = ("__str__", "is_ai_generated", "edited_at")
    list_filter = ("season__league", "season__year", "is_ai_generated")
    autocomplete_fields = ("owner",)


@admin.register(Award)
class AwardAdmin(admin.ModelAdmin):
    list_display = ("season", "category", "recipient", "detail", "is_ai_suggested")
    list_filter = ("season__league", "season__year")
    autocomplete_fields = ("recipient",)


@admin.register(RuleSection)
class RuleSectionAdmin(admin.ModelAdmin):
    list_display = ("title", "league", "sort_order")
    list_filter = ("league",)


@admin.register(League)
class LeagueAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "provider", "external_id", "first_season", "last_season")


@admin.register(TeamSeason)
class TeamSeasonAdmin(admin.ModelAdmin):
    list_display = ("team_name", "season", "owner", "record", "points_for", "final_standing")
    list_filter = ("season__league", "season__year")
    search_fields = ("team_name",)


@admin.register(Matchup)
class MatchupAdmin(admin.ModelAdmin):
    list_display = ("season", "week", "home", "home_score", "away", "away_score", "is_playoff")
    list_filter = ("season__year", "is_playoff")


# Owner needs search_fields for the autocomplete widgets above.
OwnerAdmin.search_fields = ("real_name", "display_name")
