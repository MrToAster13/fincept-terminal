"""Code-only asset tagging for X.com posts (ported from diet-bloomberg-terminal).

Reads `asset_tags.toml` (cashtags, unambiguous aliases, exclude patterns,
exclude_regex, query_group, venue_proxy) and tags posts deterministically.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TAGS_PATH = Path(__file__).resolve().parent / "asset_tags.toml"

_BEFORE = r"(?<![\w$])"
_AFTER = r"(?![\w])"
_CASH_AFTER = _AFTER + r"(?!\.[A-Za-z])"


class AssetTagsError(ValueError):
    """Raised when asset_tags.toml is invalid."""


@dataclass(frozen=True)
class AssetTags:
    symbol: str
    cashtags: tuple[str, ...]
    aliases: tuple[str, ...]
    exclude: tuple[str, ...]
    exclude_regex: tuple[str, ...] = ()
    query_group: str | None = None
    venue_proxy: bool = False
    _positive: re.Pattern[str] | None = field(default=None, repr=False, compare=False)
    _negative: re.Pattern[str] | None = field(default=None, repr=False, compare=False)

    @property
    def group(self) -> str:
        return self.query_group or self.symbol

    def positive_hit(self, text: str) -> bool:
        return bool(self._positive and self._positive.search(text))

    def exclude_hit(self, text: str) -> bool:
        return bool(self._negative and self._negative.search(text))


def _phrase(p: str) -> str:
    words = [re.escape(w) for w in p.split()]
    return _BEFORE + r"\s+".join(words) + _AFTER


def _compile_positive(cashtags: tuple[str, ...], aliases: tuple[str, ...]) -> re.Pattern[str] | None:
    parts = [_BEFORE + re.escape(c) + _CASH_AFTER for c in cashtags] + [_phrase(a) for a in aliases]
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


def _compile_negative(sym: str, exclude: tuple[str, ...], exclude_regex: tuple[str, ...]) -> re.Pattern[str] | None:
    parts = [_phrase(e) for e in exclude]
    for rx in exclude_regex:
        try:
            re.compile(rx)
        except re.error as exc:
            raise AssetTagsError(f"{sym}: invalid exclude_regex {rx!r}: {exc}") from exc
        parts.append(f"(?:{rx})")
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


def load_asset_tags(path: Path | None = None) -> dict[str, AssetTags]:
    src = path or DEFAULT_TAGS_PATH
    raw = tomllib.loads(src.read_text(encoding="utf-8"))
    assets = raw.get("assets")
    if not isinstance(assets, dict) or not assets:
        raise AssetTagsError("asset_tags.toml must define an [assets.<SYMBOL>] table")
    out: dict[str, AssetTags] = {}
    for sym, cfg in assets.items():
        if not isinstance(cfg, dict):
            raise AssetTagsError(f"{sym}: expected table")
        cashtags = tuple(str(x) for x in cfg.get("cashtags", ()))
        aliases = tuple(str(x) for x in cfg.get("aliases", ()))
        exclude = tuple(str(x) for x in cfg.get("exclude", ()))
        exclude_regex = tuple(str(x) for x in cfg.get("exclude_regex", ()))
        query_group = str(cfg["query_group"]) if cfg.get("query_group") else None
        venue_proxy = bool(cfg.get("venue_proxy", False))
        pos = _compile_positive(cashtags, aliases)
        neg = _compile_negative(sym, exclude, exclude_regex)
        out[sym] = AssetTags(
            symbol=sym,
            cashtags=cashtags,
            aliases=aliases,
            exclude=exclude,
            exclude_regex=exclude_regex,
            query_group=query_group,
            venue_proxy=venue_proxy,
            _positive=pos,
            _negative=neg,
        )
    return out


def tag_post(text: str, tags: dict[str, AssetTags] | None = None) -> tuple[set[str], set[str]]:
    """Return (matched_assets, excluded_assets) for one X post text."""
    tag_map = tags if tags is not None else load_asset_tags()
    matched: set[str] = set()
    excluded: set[str] = set()
    for sym, rule in tag_map.items():
        if rule.positive_hit(text):
            if rule.exclude_hit(text):
                excluded.add(sym)
            else:
                matched.add(sym)
    return matched, excluded


def match_assets(text: str, tags: dict[str, AssetTags] | None = None) -> set[str]:
    matched, _ = tag_post(text, tags)
    return matched
