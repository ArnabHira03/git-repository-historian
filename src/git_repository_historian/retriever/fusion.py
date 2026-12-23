from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import zip_longest

from git_repository_historian.retriever.models import EvidenceItem, Family


def best_positions(rankings: Iterable[Iterable[str]]) -> dict[str, int]:
    best: dict[str, int] = {}
    for ranking in rankings:
        for position, commit in enumerate(dict.fromkeys(ranking), start=1):
            best[commit] = min(position, best.get(commit, position))
    return best


def fused_score(positions: Mapping[Family, int], constant: int) -> float:
    return sum(1 / (constant + positions[family]) for family in Family if family in positions)


def first_ranking(items: Iterable[EvidenceItem]) -> tuple[EvidenceItem, ...]:
    ordered = sorted(items, key=_position)
    required = [item for item in ordered if item.required]
    others = [item for item in ordered if not item.required]
    return tuple(
        item for pair in zip_longest(required, others) for item in pair if item is not None
    )


def _position(item: EvidenceItem) -> tuple[float, bool, float, str]:
    commit = item.stored.commit
    _, _, body = commit.message.text.strip().partition("\n")
    return (
        -item.score,
        not body.strip(),
        -commit.author.when.timestamp(),
        commit.sha,
    )
