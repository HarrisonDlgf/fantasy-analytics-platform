import html
import re
from urllib.parse import quote

import markdown as md
from django import template
from django.utils.safestring import mark_safe
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor

register = template.Library()

SAFE_SCHEMES = {"http", "https", "mailto"}
URL_ATTRS = {"href", "src", "action", "formaction", "xlink:href", "background", "poster"}
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):")
_INVISIBLE = re.compile(r"[\x00-\x20\x7f]+")


class _StripUnsafe(Treeprocessor):
    """Drop event-handler attributes and any URL whose scheme isn't http(s)/mailto.

    `attr_list` (part of `extra`) lets Markdown set arbitrary attributes, and a
    link can point at `javascript:`. Browsers decode entities and ignore
    whitespace and control characters inside a scheme, so the check does too.
    """

    def run(self, root):
        for el in root.iter():
            for name in list(el.attrib):
                low = name.lower()
                if low.startswith("on") or low in {"style", "srcdoc"}:
                    del el.attrib[name]
                elif low in URL_ATTRS:
                    # Decode entities first: the serializer leaves `&#58;` alone and
                    # the browser turns it back into a colon.
                    value = _INVISIBLE.sub("", html.unescape(html.unescape(el.attrib[name]))).lower()
                    scheme = _SCHEME.match(value)
                    if scheme and scheme.group(1) not in SAFE_SCHEMES:
                        del el.attrib[name]


class _SafeMarkdown(Extension):
    """Treat raw HTML as text and strip unsafe attributes.

    Recaps are drafted by a language model from team names any league member
    can set, and rules come from platform settings, so neither is trusted
    markup. Removing the raw-HTML parsers makes the serializer escape `<script>`
    instead of passing it through (the replacement for the old `safe_mode`).
    """

    def extendMarkdown(self, md_instance):
        md_instance.preprocessors.deregister("html_block")
        md_instance.inlinePatterns.deregister("html")
        md_instance.treeprocessors.register(_StripUnsafe(md_instance), "strip_unsafe", 0)


def render_markdown(text: str) -> str:
    return md.markdown(text, extensions=["extra", "sane_lists", "nl2br", _SafeMarkdown()])


@register.filter(name="markdown")
def markdown_filter(text: str) -> str:
    if not text:
        return ""
    return mark_safe(render_markdown(text))


@register.filter
def ordinal_suffix(value) -> str:
    """1 -> 1st. Used for finishing places."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


@register.filter
def division_color(name: str, divisions) -> str:
    """Stable categorical hue per division, assigned in fixed order.

    Order comes from the season's own division list, so a division keeps its
    color even when another is added or a filter changes the visible set.
    """
    names = list(divisions.values()) if hasattr(divisions, "values") else list(divisions or [])
    try:
        index = names.index(name)
    except ValueError:
        index = 0
    return f"var(--cat-{(index % 4) + 1})"


@register.simple_tag(takes_context=True)
def nav_active(context, *url_names) -> str:
    match = context.get("request").resolver_match if context.get("request") else None
    if match and match.url_name in url_names:
        return "is-active"
    return ""


BALL = "#8a4b2a"
LACES = "#f4efe6"


@register.simple_tag
def favicon() -> str:
    """A brown football, as an inline data URI.

    The same ball on every league -- the tab icon says "fantasy football", not
    which league, and a per-league tint made three near-identical icons that
    were hard to tell apart in a tab strip. Transparent behind the ball so it
    sits on a light or dark tab bar equally well.

    Inline rather than a static file so it survives `build_static` without
    another asset to copy.
    """
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        # The seam runs along the ball's *long* axis and the laces cross it.
        # Drawing the seam across the short axis makes the icon read as an X.
        '<g transform="rotate(-40 16 16)">'
        f'<ellipse cx="16" cy="16" rx="12.4" ry="7.4" fill="{BALL}"/>'
        f'<path d="M11.2 16h9.6" stroke="{LACES}" stroke-width="1.6"'
        ' stroke-linecap="round"/>'
        '<path d="M13.1 13.6v4.8M15.0 13.2v5.6M17.0 13.2v5.6M18.9 13.6v4.8"'
        f' stroke="{LACES}" stroke-width="1.6" stroke-linecap="round"/>'
        "</g></svg>"
    )
    return mark_safe("data:image/svg+xml," + quote(svg, safe=""))


@register.filter
def position_color(position: str) -> str:
    """CSS var for a draft-board cell, from the validated categorical palette."""
    from .. import stats

    return f"var({stats.position_var(position)})"
