"""Code-enforced anti-hallucination number check for LLM prose.

Ported from diet-bloomberg-terminal (`terminal.council.numbers`):
- Extracts every number in prose and rejects any number not present in the
  member's deterministic FactBook.
- Rejects spelled-out number and fraction words (e.g. "three", "half", "twice").
- Masks verbatim fact labels and horizon names (4h, 1d, 1w).
- Validates explicit fact citation IDs (`unknown_cites`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol

NUMBER_WORDS: tuple[str, ...] = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    "hundred", "hundreds", "thousand", "thousands", "million", "millions", "billion", "billions",
    "dozen", "dozens", "half", "halves", "third", "thirds", "fourth", "fourths", "fifth", "fifths",
    "sixth", "sixths", "seventh", "sevenths", "eighth", "eighths", "ninth", "ninths",
    "tenth", "tenths", "quarter", "quarters", "twice", "thrice", "double", "doubled",
    "triple", "tripled", "quadruple", "quadrupled",
)  # fmt: skip

_WORD_RE = re.compile(
    r"\b(?:" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"(?P<sign>[-−])?(?P<num>(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)")
_HORIZON_RE = re.compile(r"\b(?:4h|1d|1w|52w)\b")
_NEW_VALUE_RE = re.compile(r"new value\s+(?P<sign>[-−])?(?P<num>\d+(?:\.\d+)?|\.\d+)(?!\d|\.\d)")


class FactLike(Protocol):
    id: str
    text: str
    values: tuple[Decimal, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True)
class NumberCheck:
    ok: bool
    problems: tuple[str, ...]


def to_decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _label_pattern(label: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w.,])" + re.escape(label) + r"(?!\w|[.,]\d)")


def mask_labels(text: str, labels: Iterable[str]) -> str:
    """Return `text` with every verbatim label and horizon name blanked out."""
    out = text
    for label in sorted({lb for lb in labels if lb}, key=len, reverse=True):
        out = _label_pattern(label).sub(lambda m: " " * len(m.group(0)), out)
    return _HORIZON_RE.sub(lambda m: " " * len(m.group(0)), out)


def strip_new_value_phrases(text: str, new_values: Sequence[Decimal]) -> str:
    """Remove 'new value N' only where N equals one of the candidate new values."""
    if not new_values:
        return text

    def repl(m: re.Match[str]) -> str:
        num = to_decimal(m.group("num"))
        if num is None:
            return m.group(0)
        if m.group("sign"):
            num = -num
        return " " if any(num == v for v in new_values) else m.group(0)

    return _NEW_VALUE_RE.sub(repl, text)


def extract_numbers(text: str) -> list[tuple[str, Decimal, bool]]:
    """Return (token, absolute_value, signed) for every number in `text`."""
    found: list[tuple[str, Decimal, bool]] = []
    for m in _NUMBER_RE.finditer(text):
        value = to_decimal(m.group("num"))
        if value is None:
            continue
        signed = bool(m.group("sign")) and (m.start() == 0 or not text[m.start() - 1].isalnum())
        token = m.group(0) if signed else m.group("num")
        found.append((token, value, signed))
    return found


def check_prose(
    text: str,
    facts: Iterable[FactLike],
    new_values: Sequence[Decimal] = (),
    extra_labels: Iterable[str] = (),
) -> NumberCheck:
    """Run the anti-hallucination number check on one member's prose."""
    facts_list = list(facts)
    values = {v for f in facts_list for v in f.values}
    absolute = {abs(v) for v in values}
    labels = [lb for f in facts_list for lb in f.labels] + list(extra_labels)
    problems: list[str] = []
    stripped = strip_new_value_phrases(text, new_values)
    masked = mask_labels(stripped, labels)
    for m in _WORD_RE.finditer(masked):
        problems.append(f"number word {m.group(0)!r}")
    for token, value, signed in extract_numbers(masked):
        ok = (-value in values) if signed else (value in absolute)
        if not ok:
            problems.append(f"number {token} is not in the facts")
    return NumberCheck(not problems, tuple(problems))


def unknown_cites(cites: Iterable[str], facts: Iterable[FactLike]) -> list[str]:
    known = {f.id for f in facts}
    return [c for c in cites if c not in known]
