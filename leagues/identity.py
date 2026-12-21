"""Resolving platform accounts into people.

A stable uid gets you most of the way, but not all of it: over a decade
people abandon an ESPN account and make a new one, so one human can hold several
uids. Three passes, in order:

1. **Group by uid.** Handles change, uids don't. `jsmith2019` and `The Smith Show`
   share a uid, so that merge is free.
2. **Auto-merge identical names.** Two uids whose real names normalize the same
   ("Sam O'Neill" / "Sam ONeill") are the same person. Only applied
   when their active seasons don't overlap -- overlapping years mean two people
   who happen to share a name, or a co-ownership, not one person.
3. **Explicit merge groups from config.** For the rest ("Robert Vale" ->
   "Bob Vale"), because guessing at nicknames is how you silently merge a
   father and a son.

Managers vs. co-owners: a uid that has never been a team's *primary* owner is a
co-owner only (a spouse or parent on someone else's team) and is kept as a
person but excluded from manager listings and all-time records.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


def normalize_name(name: str) -> str:
    stripped = unicodedata.normalize("NFKD", name or "")
    stripped = "".join(c for c in stripped if not unicodedata.combining(c))
    return re.sub(r"[^a-z]", "", stripped.lower())


def title_case_name(name: str) -> str:
    """Capitalize names people typed in lowercase, without wrecking the rest.

    A word is only capitalized when it is *entirely* lowercase, so "sam vale"
    becomes "Sam Vale" while "TJ Moreno" survives (plain `.title()` would flatten
    it to "Tj Moreno"). Hyphen and apostrophe parts are treated as their own
    words, so "Ruiz-garcia" -> "Ruiz-Garcia" and "O'Neill" is left alone.
    """

    def fix_part(part: str) -> str:
        return part.capitalize() if part and part.islower() else part

    def fix_word(word: str) -> str:
        return re.sub(r"[^-']+", lambda m: fix_part(m.group()), word)

    return " ".join(fix_word(w) for w in (name or "").split())


@dataclass
class ResolvedPerson:
    key: str  # canonical uid
    uids: set[str] = field(default_factory=set)
    real_name: str = ""
    display_name: str = ""
    handles: list[str] = field(default_factory=list)
    avatar_url: str = ""
    is_manager: bool = False
    name_is_override: bool = False
    primary_years: set[int] = field(default_factory=set)
    co_years: set[int] = field(default_factory=set)

    @property
    def name(self) -> str:
        return self.real_name or self.display_name


class Resolver:
    def __init__(self, cfg: dict):
        identity = cfg.get("identity", {}) or {}
        self.name_overrides: dict[str, str] = {
            k: v for k, v in (identity.get("name_overrides") or {}).items()
            if not k.startswith("_")
        }
        self.merge_groups = _as_groups(identity.get("merge_groups"))
        self.never_merge = _as_groups(identity.get("never_merge"))
        self.exclude_uids: set[str] = set(identity.get("exclude_uids") or [])

    def resolve(self, seasons: list[dict]) -> tuple[dict[str, ResolvedPerson], dict[str, str]]:
        """Returns (people by canonical key, uid -> canonical key)."""
        raw = self._collect(seasons)
        parent = {uid: uid for uid in raw}
        # Primary seasons for the whole merged group, not just one account.
        group_primary = {uid: set(info["primary"]) for uid, info in raw.items()}

        def find(u):
            while parent[u] != u:
                parent[u] = parent[parent[u]]
                u = parent[u]
            return u

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                # Keep the uid with the most primary seasons as canonical.
                keep, drop = sorted(
                    (ra, rb), key=lambda u: (-len(raw[u]["primary"]), u)
                )
                parent[drop] = keep
                group_primary[keep] |= group_primary[drop]

        blocked = {
            frozenset(pair)
            for group in self.never_merge
            for pair in _pairs(group)
        }

        # Pass 2 -- identical normalized names with no overlapping seasons.
        by_name: dict[str, list[str]] = {}
        for uid, info in raw.items():
            for nm in info["names"]:
                key = normalize_name(nm)
                if key:
                    by_name.setdefault(key, []).append(uid)
        for uids in by_name.values():
            uids = sorted(set(uids))
            for a, b in _pairs(uids):
                if frozenset((a, b)) in blocked:
                    continue
                # Compare the *groups*, not the two accounts. Three same-named
                # accounts where two overlap would otherwise merge transitively
                # via the third and silently fuse two different people.
                if group_primary[find(a)] & group_primary[find(b)]:
                    continue  # both managed a team the same year -> two people
                union(a, b)

        # Pass 3 -- explicit config merges.
        for group in self.merge_groups:
            present = [u for u in group if u in raw]
            for a, b in _pairs(present):
                union(a, b)

        # Build the merged people.
        people: dict[str, ResolvedPerson] = {}
        for uid in raw:
            key = find(uid)
            person = people.setdefault(key, ResolvedPerson(key=key))
            info = raw[uid]
            person.uids.add(uid)
            person.primary_years |= info["primary"]
            person.co_years |= info["co"]

        for person in people.values():
            # Sorted, with the uid as the final tiebreaker: two accounts active
            # in the same year would otherwise pick a winner by set-iteration
            # order, and the person's name would change between seed runs.
            latest = max(
                (raw[u] for u in sorted(person.uids)),
                key=lambda i: (
                    max(i["primary"] | i["co"] | {0}),
                    len(i["primary"]),
                    i["uid"],
                ),
            )
            person.display_name = latest["handle"]
            person.avatar_url = next(
                (raw[u]["avatar"] for u in sorted(person.uids) if raw[u]["avatar"]), ""
            )
            # An override on the canonical uid wins; otherwise take the first by
            # uid order so a merged person's name never depends on set ordering.
            override = self.name_overrides.get(person.key) or next(
                (self.name_overrides[u] for u in sorted(person.uids) if u in self.name_overrides),
                None,
            )
            person.real_name = override or title_case_name(latest["latest_name"])
            person.name_is_override = override is not None
            person.handles = sorted(
                {h for u in person.uids for h in raw[u]["handles"]}
            )
            person.is_manager = bool(person.primary_years) and not (
                person.uids & self.exclude_uids
            )

        uid_to_key = {uid: find(uid) for uid in raw}
        return people, uid_to_key

    @staticmethod
    def _collect(seasons: list[dict]) -> dict[str, dict]:
        raw: dict[str, dict] = {}
        for season in seasons:
            year = season["year"]
            for team in season["teams"]:
                for position, owner in enumerate(team.get("owners") or []):
                    uid = owner["uid"]
                    if not uid:
                        continue
                    info = raw.setdefault(
                        uid,
                        {
                            "uid": uid,
                            "names": set(),
                            "handles": set(),
                            "primary": set(),
                            "co": set(),
                            "handle": "",
                            "latest_name": "",
                            "avatar": "",
                            "_latest_year": -1,
                        },
                    )
                    full = f"{owner.get('first_name','')} {owner.get('last_name','')}".strip()
                    if full:
                        info["names"].add(full)
                    if owner.get("display_name"):
                        info["handles"].add(owner["display_name"])
                    (info["primary"] if position == 0 else info["co"]).add(year)
                    if year >= info["_latest_year"]:
                        info["_latest_year"] = year
                        info["handle"] = owner.get("display_name") or info["handle"]
                        info["latest_name"] = full or info["latest_name"]
                    if position == 0 and team.get("logo_url"):
                        info["avatar"] = team["logo_url"]
        return raw


def _as_groups(raw) -> list[list[str]]:
    """Groups may be a bare list of uids or {"_who": ..., "uids": [...]}."""
    out: list[list[str]] = []
    for group in raw or []:
        uids = group.get("uids", []) if isinstance(group, dict) else group
        if len(uids) > 1:
            out.append(list(uids))
    return out


def _pairs(items):
    items = list(items)
    return [(items[i], items[j]) for i in range(len(items)) for j in range(i + 1, len(items))]
