from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    Completeness,
    ContainsAnswer,
    Gap,
    GapCause,
    LimitRecord,
    MergeState,
)

T = TypeVar("T")

_RANK = {
    Completeness.COMPLETE: 0,
    Completeness.PARTIAL: 1,
    Completeness.UNKNOWN: 2,
}


def merge_gaps(*groups: Iterable[Gap]) -> tuple[Gap, ...]:
    seen: set[Gap] = set()
    merged: list[Gap] = []
    for group in groups:
        for gap in group:
            if gap not in seen:
                seen.add(gap)
                merged.append(gap)
    return tuple(merged)


def combine(*certainties: Certainty) -> Certainty:
    if not certainties:
        return COMPLETE
    worst = max((c.completeness for c in certainties), key=_RANK.__getitem__)
    if worst is Completeness.COMPLETE:
        return COMPLETE
    return Certainty(worst, merge_gaps(*(c.reasons for c in certainties)))


def partial(*gaps: Gap) -> Certainty:
    return Certainty(Completeness.PARTIAL, merge_gaps(gaps))


def unknown(*gaps: Gap) -> Certainty:
    return Certainty(Completeness.UNKNOWN, merge_gaps(gaps))


def with_gaps(certainty: Certainty, *gaps: Gap) -> Certainty:
    if not gaps:
        return certainty
    return combine(certainty, partial(*gaps))


def is_complete(certainty: Certainty) -> bool:
    return certainty.completeness is Completeness.COMPLETE


def shallow_gap(affected: str, *object_ids: str) -> Gap:
    return Gap(GapCause.SHALLOW_BOUNDARY, affected, tuple(object_ids))


def other_file_gap(affected: str, *object_ids: str) -> Gap:
    return Gap(GapCause.CONTINUES_IN_OTHER_FILE, affected, tuple(object_ids))


def merge_base_gap(affected: str, *object_ids: str) -> Gap:
    return Gap(GapCause.NO_SINGLE_MERGE_BASE, affected, tuple(object_ids))


def missing_object_gap(affected: str, *object_ids: str) -> Gap:
    return Gap(GapCause.MISSING_OBJECT, affected, tuple(object_ids))


def damaged_object_gap(affected: str, *object_ids: str) -> Gap:
    return Gap(GapCause.DAMAGED_OBJECT, affected, tuple(object_ids))


def limit_gap(limit: LimitRecord, affected: str | None = None) -> Gap:
    return Gap(
        GapCause.LIMIT_REACHED,
        limit.affected if affected is None else affected,
        limit=limit,
    )


def branches_not_fetched_gap(affected: str) -> Gap:
    return Gap(GapCause.BRANCHES_NOT_FETCHED, affected)


def answer_or_unknown(value_when_complete: T, certainty: Certainty) -> T | None:
    return value_when_complete if is_complete(certainty) else None


def contains_answer(found: bool | None, certainty: Certainty) -> ContainsAnswer:
    if found is True:
        return ContainsAnswer.YES
    if found is False and is_complete(certainty):
        return ContainsAnswer.NO
    return ContainsAnswer.UNKNOWN


def merge_state(merged: bool | None, certainty: Certainty) -> MergeState:
    if merged is True:
        return MergeState.MERGED
    if merged is False and is_complete(certainty):
        return MergeState.UNMERGED
    return MergeState.UNKNOWN


_CONFIG_TRUE = frozenset({b"", b"true", b"yes", b"on", b"1"})
_BRANCH_SOURCES = frozenset({"refs/heads/*", "refs/*"})


def config_true(value: bytes) -> bool:
    return value.strip().lower() in _CONFIG_TRUE


def remote_setting(key: str) -> tuple[str, str] | None:
    first = key.find(".")
    last = key.rfind(".")
    if first < 0 or last <= first or key[:first].lower() != "remote":
        return None
    return key[first + 1 : last], key[last + 1 :].lower()


def partial_clone_configured(entries: Iterable[tuple[str, bytes]]) -> bool:
    for key, value in entries:
        if key.lower() == "extensions.partialclone" and value.strip():
            return True
        setting = remote_setting(key)
        if setting is None:
            continue
        variable = setting[1]
        if variable == "promisor" and config_true(value):
            return True
        if variable == "partialclonefilter" and value.strip():
            return True
    return False


def refspec_covers_branches(refspec: str) -> bool:
    spec = refspec.strip()
    if not spec or spec.startswith("^"):
        return False
    source = spec.lstrip("+").split(":", 1)[0]
    return source in _BRANCH_SOURCES


def fetch_refspecs(entries: Iterable[tuple[str, bytes]]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for key, value in entries:
        setting = remote_setting(key)
        if setting is None:
            continue
        remote, variable = setting
        found.setdefault(remote, [])
        if variable == "fetch":
            found[remote].append(value.decode("utf-8", "replace"))
    return found


def single_branch_state(entries: Iterable[tuple[str, bytes]]) -> bool | None:
    remotes = fetch_refspecs(entries)
    with_fetch = [specs for specs in remotes.values() if specs]
    if not with_fetch:
        return None
    return not all(any(refspec_covers_branches(spec) for spec in specs) for specs in with_fetch)


def has_remotes(entries: Iterable[tuple[str, bytes]]) -> bool:
    return bool(fetch_refspecs(entries))
