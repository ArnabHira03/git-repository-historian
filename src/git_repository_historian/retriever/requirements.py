from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Final

from git_repository_historian.retriever.models import (
    EvidenceItem,
    Expected,
    Family,
    Findings,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Verification,
)
from git_repository_historian.store.models import CodeStatus, IndexState

_CODE_UNREAD: Final = (
    CodeStatus.WAITING,
    CodeStatus.CONTENT_MISSING,
    CodeStatus.LIMIT_REACHED,
    CodeStatus.WITHHELD,
)


@lru_cache(maxsize=16)
def _pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    wording = "|".join(r"\s+".join(map(re.escape, word.split())) for word in words)
    return re.compile(rf"(?<!\w)(?:{wording})(?!\w)", re.IGNORECASE)


def reasons_in(text: str, words: tuple[str, ...]) -> tuple[str, ...]:
    found = (" ".join(match[0].lower().split()) for match in _pattern(words).finditer(text))
    return tuple(dict.fromkeys(found))


def check(
    expected: Iterable[Expected],
    items: Iterable[EvidenceItem],
    findings: Iterable[Findings],
    state: IndexState,
    reason_words: tuple[str, ...],
) -> tuple[Requirement, ...]:
    verified = {
        item.stored.commit.sha: item for item in items if item.verification is Verification.VERIFIED
    }
    results = tuple(findings)
    return tuple(_checked(need, verified, results, state, reason_words) for need in expected)


def _checked(
    need: Expected,
    verified: Mapping[str, EvidenceItem],
    findings: tuple[Findings, ...],
    state: IndexState,
    reason_words: tuple[str, ...],
) -> Requirement:
    available = found = 0
    supporting: list[str] = []
    wording: list[str] = []
    satisfied = False
    settled = state.history_complete and not any(
        state.coverage.code.get(status, 0) for status in _CODE_UNREAD
    )

    if not need.possible:
        pass
    elif need.kind is RequirementKind.OWNERSHIP_RESULT:
        satisfied = _has_owners(need, findings)
        available = found = int(satisfied)
    elif need.kind is RequirementKind.REASON:
        candidates = tuple(dict.fromkeys(commit for group in need.groups for commit in group))
        available = len(candidates)
        for commit in candidates:
            item = verified.get(commit)
            words = () if item is None else _reasons(need, item, reason_words)
            if words:
                supporting.append(commit)
                wording.extend(words)
        found = len(supporting)
        satisfied = found >= need.asked
        settled = settled and all(commit in verified for commit in candidates)
    else:
        available = len(need.groups)
        for group in need.groups:
            seen = [commit for commit in dict.fromkeys(group) if commit in verified]
            supporting.extend(seen)
            if len(seen) >= min(need.each, len(set(group))):
                found += 1
        satisfied = found == available
        settled = settled and satisfied
        if need.kind is RequirementKind.INTRODUCTION and not available:
            satisfied = False

    if satisfied and (state.history_complete or need.kind is RequirementKind.REASON):
        status = RequirementStatus.MET
    elif satisfied or not settled:
        status = RequirementStatus.UNKNOWN
    else:
        status = RequirementStatus.NOT_MET
    return Requirement(
        intent=need.intent,
        kind=need.kind,
        status=status,
        target=need.target,
        needed=need.asked,
        available=available,
        found=found,
        file=need.file,
        commits=tuple(dict.fromkeys(supporting)),
        reason_words=tuple(dict.fromkeys(wording)),
    )


def _reasons(need: Expected, item: EvidenceItem, words: tuple[str, ...]) -> tuple[str, ...]:
    changes = item.patch is not None and bool(item.patch.files)
    if need.target is not None and not changes and Family.MESSAGE not in item.positions:
        return ()
    return reasons_in(item.stored.commit.message.text, words)


def _has_owners(need: Expected, findings: tuple[Findings, ...]) -> bool:
    return any(
        item.target == need.target
        and (item.representative is None or item.representative.path == need.file)
        and item.ownership is not None
        and bool(item.ownership.owners)
        for item in findings
    )
