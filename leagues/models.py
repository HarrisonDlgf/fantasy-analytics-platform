from django.db import models
from django.utils import timezone


class League(models.Model):
    """One fantasy league. Rows are scoped to it so a single codebase can serve
    several leagues; a deploy serves whichever slug ACTIVE_LEAGUE names."""

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    short_name = models.CharField(max_length=40, blank=True)
    tagline = models.CharField(max_length=200, blank=True)
    provider = models.CharField(max_length=20, default="espn")
    external_id = models.CharField(max_length=40)
    first_season = models.PositiveIntegerField()
    last_season = models.PositiveIntegerField()
    current_season = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Owner(models.Model):
    """A person, keyed by the platform's stable user id.

    Display handles change between seasons (`jvale04` -> `Jordan Vale`);
    the uid does not, so seasons merge onto one person without a hand-kept map.
    """

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="owners")
    uid = models.CharField(max_length=80, help_text="Platform-stable id (ESPN SWID GUID).")
    display_name = models.CharField(max_length=120, help_text="Most recent platform handle.")
    real_name = models.CharField(max_length=120, blank=True)
    aliases = models.JSONField(default=list, blank=True, help_text="Every handle ever used.")

    avatar_url = models.URLField(blank=True, help_text="Platform avatar, used as fallback.")
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True)
    bio = models.TextField(blank=True)
    tagline = models.CharField(max_length=160, blank=True)

    is_manager = models.BooleanField(
        default=True,
        help_text="False for people who only ever co-owned someone else's team.",
    )
    is_active = models.BooleanField(default=False, help_text="Rostered in the current season.")
    current_team_name = models.CharField(max_length=120, blank=True)
    current_division = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["real_name", "display_name"]
        constraints = [
            models.UniqueConstraint(fields=["league", "uid"], name="uniq_owner_per_league")
        ]

    def __str__(self):
        return self.name

    @property
    def name(self) -> str:
        return self.real_name or self.display_name

    @property
    def initials(self) -> str:
        parts = [p for p in self.name.replace(".", " ").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    @property
    def avatar_src(self) -> str:
        if self.avatar:
            return self.avatar.url
        return self.avatar_url or ""


class Season(models.Model):
    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="seasons")
    year = models.PositiveIntegerField()
    league_name = models.CharField(
        max_length=120, blank=True, help_text="What the league was called that year."
    )
    team_count = models.PositiveIntegerField(default=0)
    reg_season_weeks = models.PositiveIntegerField(default=0)
    playoff_team_count = models.PositiveIntegerField(default=0)
    divisions = models.JSONField(default=dict, blank=True)
    is_complete = models.BooleanField(default=True)
    # A dynasty rookie draft is four linear rounds; a redraft is sixteen snake
    # rounds. The board is drawn from these rather than assuming either.
    draft_type = models.CharField(max_length=20, blank=True)
    draft_rounds = models.PositiveIntegerField(default=0)

    champion = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.SET_NULL, related_name="titles_won"
    )
    runner_up = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.SET_NULL, related_name="runner_ups"
    )
    last_place = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.SET_NULL, related_name="wooden_spoons"
    )
    best_regular_season = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.SET_NULL, related_name="best_reg_seasons"
    )

    class Meta:
        ordering = ["-year"]
        constraints = [
            models.UniqueConstraint(fields=["league", "year"], name="uniq_season_per_league")
        ]

    def __str__(self):
        return f"{self.league.short_name or self.league.name} {self.year}"


class TeamSeason(models.Model):
    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="team_seasons")
    owner = models.ForeignKey(Owner, on_delete=models.CASCADE, related_name="team_seasons")
    co_owners = models.ManyToManyField(Owner, blank=True, related_name="co_owned_seasons")

    external_team_id = models.IntegerField(default=0)
    team_name = models.CharField(max_length=140)
    abbrev = models.CharField(max_length=12, blank=True)
    logo_url = models.URLField(blank=True, max_length=500)

    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    ties = models.IntegerField(default=0)
    points_for = models.FloatField(default=0)
    points_against = models.FloatField(default=0)
    regular_standing = models.IntegerField(default=0)
    final_standing = models.IntegerField(default=0)
    division_name = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["final_standing"]
        constraints = [
            models.UniqueConstraint(
                fields=["season", "external_team_id"], name="uniq_team_per_season"
            )
        ]

    def __str__(self):
        return f"{self.team_name} ({self.season.year})"

    @property
    def record(self) -> str:
        base = f"{self.wins}-{self.losses}"
        return f"{base}-{self.ties}" if self.ties else base

    @property
    def games(self) -> int:
        return self.wins + self.losses + self.ties

    @property
    def ppg(self) -> float:
        return round(self.points_for / self.games, 1) if self.games else 0.0


class Matchup(models.Model):
    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="matchups")
    week = models.PositiveIntegerField()
    home = models.ForeignKey(TeamSeason, on_delete=models.CASCADE, related_name="home_matchups")
    away = models.ForeignKey(TeamSeason, on_delete=models.CASCADE, related_name="away_matchups")
    home_score = models.FloatField(default=0)
    away_score = models.FloatField(default=0)
    is_playoff = models.BooleanField(default=False)

    class Meta:
        ordering = ["season", "week"]
        constraints = [
            models.UniqueConstraint(
                fields=["season", "week", "home", "away"], name="uniq_matchup"
            )
        ]

    def __str__(self):
        return f"{self.season.year} wk{self.week}: {self.home.team_name} vs {self.away.team_name}"

    @property
    def margin(self) -> float:
        return round(abs(self.home_score - self.away_score), 2)

    @property
    def total(self) -> float:
        return round(self.home_score + self.away_score, 2)


class RosterSpot(models.Model):
    """One lineup slot in one week.

    Stored for every week of every season. Lineups go back to the first season —
    2019+ from the box-score endpoint, earlier years from ESPN's `leagueHistory`
    fallback — but per-player scoring only exists from 2018 on, so `points` is
    zero for the early years rather than missing.
    """

    team_season = models.ForeignKey(
        TeamSeason, on_delete=models.CASCADE, related_name="roster_spots"
    )
    week = models.PositiveIntegerField()
    slot = models.CharField(max_length=12, help_text="Lineup slot, e.g. QB, RB, FLEX, BE.")
    position = models.CharField(max_length=12, blank=True)
    player_name = models.CharField(max_length=120)
    pro_team = models.CharField(max_length=12, blank=True)
    points = models.FloatField(default=0)
    projected = models.FloatField(default=0)
    is_starter = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        indexes = [models.Index(fields=["team_season", "week"])]

    def __str__(self):
        return f"{self.player_name} ({self.slot})"

    @property
    def delta(self) -> float:
        return round(self.points - self.projected, 1)


# -- Editable content surfaces ------------------------------------------------


class Award(models.Model):
    """A superlative row. Seeded from data or AI, then edited in the admin."""

    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="awards")
    category = models.CharField(max_length=120)
    recipient = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.SET_NULL, related_name="awards"
    )
    detail = models.CharField(max_length=300, blank=True)
    is_ai_suggested = models.BooleanField(default=False)
    is_quote = models.BooleanField(default=False, help_text="Render in italics, no recipient.")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.season.year} — {self.category}"


class Recap(models.Model):
    """Season recap (owner blank) or a per-team recap (owner set)."""

    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="recaps")
    owner = models.ForeignKey(
        Owner, null=True, blank=True, on_delete=models.CASCADE, related_name="recaps"
    )
    headline = models.CharField(max_length=200, blank=True)
    body_markdown = models.TextField(blank=True)
    is_ai_generated = models.BooleanField(default=False)
    edited_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-season__year", "owner__real_name"]
        constraints = [
            models.UniqueConstraint(fields=["season", "owner"], name="uniq_recap_per_target")
        ]

    def __str__(self):
        who = self.owner.name if self.owner else "Season"
        return f"{self.season.year} {who} recap"


class RuleSection(models.Model):
    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="rule_sections")
    title = models.CharField(max_length=140)
    body_markdown = models.TextField(blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.title


class DraftPick(models.Model):
    """One selection in one season's draft.

    Kept separate from RosterSpot because a pick is a decision, not a lineup:
    it belongs to the team that made it even if the player was cut in week two,
    and it survives a season where he never started at all.
    """

    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="draft_picks")
    team_season = models.ForeignKey(
        TeamSeason, on_delete=models.CASCADE, related_name="draft_picks"
    )
    overall = models.PositiveIntegerField()
    round_num = models.PositiveIntegerField()
    slot = models.PositiveIntegerField(help_text="Position within the round.")
    player_name = models.CharField(max_length=120)
    position = models.CharField(max_length=12, blank=True)
    pro_team = models.CharField(max_length=12, blank=True)
    bid_amount = models.FloatField(default=0, help_text="Auction leagues only.")
    is_keeper = models.BooleanField(default=False)

    class Meta:
        ordering = ["overall"]
        indexes = [models.Index(fields=["season", "overall"])]
        constraints = [
            models.UniqueConstraint(fields=["season", "overall"], name="uniq_pick_per_season")
        ]

    def __str__(self):
        return f"{self.season.year} {self.round_num}.{self.slot} {self.player_name}"
