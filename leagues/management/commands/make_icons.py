"""Generate the PNG icons and link-preview card for a league.

    python manage.py make_icons
    ACTIVE_LEAGUE=nightowl python manage.py make_icons

Why PNGs when the favicon is already an inline SVG: iOS Safari won't use an SVG
data URI for a home-screen or bookmark icon, so it falls back to a screenshot
or its own compass glyph. Messaging apps won't render one as a link preview
either. Both want a real raster file at a real URL.

Writes to static/img/<slug>/ so the dev server and the static export both serve
them from the same place.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from PIL import Image, ImageDraw, ImageFont

from ... import league_config
from ...models import League

BALL = (138, 75, 42, 255)
LACES = (244, 239, 230, 255)


def _hex(value: str, fallback: str) -> tuple[int, int, int, int]:
    raw = (value or fallback).lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), 255)


def _font(size: int, bold: bool = True):
    """A real system font if one is there, else PIL's bitmap default."""
    for path in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if path and Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def draw_football(size: int, angle: int = -40) -> Image.Image:
    """A brown football on transparency, drawn big and downsampled for edges."""
    scale = 4
    box = size * scale
    layer = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    cx = cy = box / 2
    rx, ry = box * 0.39, box * 0.23
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=BALL)

    w = max(2, int(box * 0.016))
    d.line([(cx - rx * 0.44, cy), (cx + rx * 0.44, cy)], fill=LACES, width=w)
    for i in (-1.5, -0.5, 0.5, 1.5):
        x = cx + i * rx * 0.20
        d.line([(x, cy - ry * 0.40), (x, cy + ry * 0.40)], fill=LACES, width=w)

    return layer.rotate(angle, resample=Image.BICUBIC).resize(
        (size, size), Image.LANCZOS
    )


class Command(BaseCommand):
    help = "Generate PNG icons and an Open Graph card for the league."

    def add_arguments(self, parser):
        parser.add_argument("--league", default=None)

    def handle(self, *args, **opts):
        slug = opts["league"] or settings.ACTIVE_LEAGUE
        league = League.objects.filter(slug=slug).first()
        if league is None:
            raise CommandError(f"League '{slug}' is not seeded.")
        cfg = league_config.load(slug)
        theme = cfg.get("theme") or {}

        accent = _hex(theme.get("accent"), "#d9a441")
        surface = _hex(theme.get("surface_sunken"), "#0b0d0f")
        text = _hex(theme.get("text"), "#eef1f3")
        dim = _hex(theme.get("text_dim"), "#9aa5ae")

        out = Path(settings.BASE_DIR) / "static" / "img" / slug
        out.mkdir(parents=True, exist_ok=True)

        # -- app icons: the ball on the league's own dark surface ----------
        for size in (180, 192, 512):
            icon = Image.new("RGBA", (size, size), surface)
            ball = draw_football(int(size * 0.86))
            icon.alpha_composite(ball, ((size - ball.width) // 2,) * 2)
            icon.convert("RGB").save(out / f"icon-{size}.png")

        # 32px favicon: laces vanish at this size, so the ball is drawn alone
        # and larger rather than rendering as brown mush.
        small = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        small.alpha_composite(draw_football(32, angle=-40))
        small.save(out / "favicon-32.png")

        self._og_card(out, league, cfg, accent, surface, text, dim)
        self.stdout.write(
            self.style.SUCCESS(f"Icons and share card written to {out}")
        )

    def _og_card(self, out: Path, league, cfg, accent, surface, text, dim):
        """1200x630 link preview -- the card a group chat renders."""
        W, H = 1200, 630
        card = Image.new("RGB", (W, H), surface[:3])
        d = ImageDraw.Draw(card)

        # A soft accent wash in the top-left, echoing the site's hero. Built as
        # a small radial mask scaled up -- stacking concentric ellipses instead
        # leaves a visible hard edge where the largest one lands.
        m = 96
        mask = Image.new("L", (m, m), 0)
        md = ImageDraw.Draw(mask)
        for i in range(m // 2, 0, -1):
            md.ellipse([m // 2 - i, m // 2 - i, m // 2 + i, m // 2 + i],
                       fill=int(70 * (1 - i / (m / 2)) ** 1.6))
        mask = mask.resize((int(W * 1.5), int(H * 2.2)), Image.BICUBIC)
        wash = Image.new("RGB", mask.size, accent[:3])
        card.paste(wash, (-int(W * 0.45), -int(H * 1.1)), mask)
        d = ImageDraw.Draw(card)

        ball = draw_football(196)
        card.paste(ball, (84, 232), ball)

        x = 320
        name = (cfg.get("site_title") or league.name).upper()
        # Shrink long names to fit the card instead of running off the edge.
        size = 76
        while size > 40 and d.textlength(name, font=_font(size)) > W - x - 60:
            size -= 2
        d.text((x, 236 + (76 - size) // 2), name, font=_font(size), fill=accent[:3])

        span = f"{league.first_season}–{league.last_season}"
        seasons = league.seasons.filter(is_complete=True).count()
        d.text(
            (x, 336),
            f"{span}  ·  {seasons} seasons  ·  {league.owners.filter(is_manager=True).count()} managers",
            font=_font(30, bold=False),
            fill=text[:3],
        )
        tagline = (cfg.get("tagline") or "").strip()
        if tagline:
            d.text((x, 384), tagline, font=_font(27, bold=False), fill=dim[:3])

        d.line([(x, 452), (x + 300, 452)], fill=accent[:3], width=3)
        card.save(out / "og.png", optimize=True)
