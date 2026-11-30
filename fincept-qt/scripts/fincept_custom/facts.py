"""Deterministic FactBook for code-computed facts passed to LLM agents."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str
    text: str
    values: tuple[Decimal, ...] = ()
    labels: tuple[str, ...] = ()
    source: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "values": [str(v) for v in self.values],
            "labels": list(self.labels),
            "source": self.source,
        }


class FactBook:
    """Issues stable F1, F2, ... IDs for one run."""

    def __init__(self) -> None:
        self.facts: list[Fact] = []

    def add(
        self,
        kind: str,
        text: str,
        values: Iterable[Decimal | int | str] = (),
        labels: Iterable[str] = (),
        source: str | None = None,
    ) -> Fact:
        dec_values = tuple(v if isinstance(v, Decimal) else Decimal(str(v)) for v in values)
        fact = Fact(
            id=f"F{len(self.facts) + 1}",
            kind=kind,
            text=text,
            values=dec_values,
            labels=tuple(labels),
            source=source,
        )
        self.facts.append(fact)
        return fact

    def render(self) -> str:
        return "\n".join(f"{f.id}: {f.text}" for f in self.facts)

    def as_json(self) -> list[dict[str, Any]]:
        return [f.as_json() for f in self.facts]


def render_facts(facts: Sequence[Fact]) -> str:
    return "\n".join(f"{f.id}: {f.text}" for f in facts)
