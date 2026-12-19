from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from git_repository_historian.models import (
    COMPLETE,
    BaselineResult,
    BranchStatus,
    BranchStatusResult,
    Certainty,
    ContainsAnswer,
    Gap,
    MergeState,
    ObjectType,
    ReaderWarning,
    Ref,
    RefContainment,
    RefKind,
    RefsContainingResult,
    RefsResult,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader._baseline import choose_baseline
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import run_checked
from git_repository_historian.reader._objects import ObjectData, header_lines, read_objects
from git_repository_historian.reader._refs import read_refs
from git_repository_historian.reader._repo_state import COMMIT_HEADER_BYTES, boundary_parents
from git_repository_historian.reader.arguments import check_object_id, is_object_id_bytes
from git_repository_historian.reader.coverage import (
    combine,
    contains_answer,
    damaged_object_gap,
    merge_state,
    missing_object_gap,
    partial,
    shallow_gap,
    unknown,
)
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.git import (
    cmd_merge_base_all,
    cmd_merge_base_is_ancestor,
    cmd_rev_list_left_right_count,
)

STATUS_OPERATION = "branch status"
CONTAINING_OPERATION = "refs containing"
_BRANCH_PREFIXES = ("refs/heads/", "refs/remotes/")
_OFFSET = re.compile(rb"[+-][0-9]{4}")


def _shallow_ids(context: RepoContext, snapshot: Snapshot) -> tuple[str, ...]:
    found = boundary_parents(context, snapshot.shallow_boundary)
    return tuple(dict.fromkeys((*found.missing_parents, *found.missing_boundary)))


def _ref_gaps(refs: RefsResult, name: str) -> tuple[Gap, ...]:
    return tuple(gap for gap in refs.certainty.reasons if gap.affected == name)


def _ref_warnings(refs: RefsResult) -> tuple[ReaderWarning, ...]:
    return tuple(w for w in refs.warnings if w.code is WarningCode.UNREADABLE_REF_TARGET)


def _is_ancestor(context: RepoContext, ancestor: str, descendant: str, operation: str) -> bool:
    result = run_checked(
        context.runner,
        cmd_merge_base_is_ancestor(ancestor, descendant),
        operation=operation,
        fmt=context.object_format,
        needed=(ancestor, descendant),
        accept=(0, 1),
    )
    return result.returncode == 0


def _merge_bases(context: RepoContext, first: str, second: str) -> tuple[str, ...]:
    result = run_checked(
        context.runner,
        cmd_merge_base_all(first, second),
        operation=STATUS_OPERATION,
        fmt=context.object_format,
        needed=(first, second),
        accept=(0, 1),
    )
    lines = result.stdout.split()
    if result.returncode == 1:
        if lines:
            raise ParseError("unexpected merge base output from Git", operation=STATUS_OPERATION)
        return ()
    length = context.object_format.hex_length
    if not lines or any(len(line) != length or not is_object_id_bytes(line) for line in lines):
        raise ParseError("unexpected merge base output from Git", operation=STATUS_OPERATION)
    return tuple(dict.fromkeys(line.decode("ascii") for line in lines))


def _counts(context: RepoContext, baseline: str, tip: str) -> tuple[int, int]:
    result = run_checked(
        context.runner,
        cmd_rev_list_left_right_count(baseline, tip),
        operation=STATUS_OPERATION,
        fmt=context.object_format,
        needed=(baseline, tip),
    )
    parts = result.stdout.strip().split(b"\t")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ParseError("unexpected count output from Git", operation=STATUS_OPERATION)
    return int(parts[0]), int(parts[1])


def _committer_date(item: ObjectData) -> datetime:
    parsed = header_lines(item.data)
    if parsed is not None:
        lines = parsed[0]
    elif item.complete:
        lines = item.data.split(b"\n")
    else:
        raise ParseError("commit header is incomplete", operation=STATUS_OPERATION)
    for line in lines:
        if not line.startswith(b"committer "):
            continue
        parts = line.rsplit(b" ", 2)
        if len(parts) == 3 and parts[1].isdigit() and _OFFSET.fullmatch(parts[2]):
            sign = -1 if parts[2][:1] == b"-" else 1
            minutes = int(parts[2][1:3]) * 60 + int(parts[2][3:5])
            zone = timezone(timedelta(minutes=sign * minutes))
            try:
                return datetime.fromtimestamp(int(parts[1]), tz=zone)
            except (OverflowError, OSError, ValueError):
                break
        break
    raise ParseError("commit has no readable committer date", operation=STATUS_OPERATION)


def _dates(context: RepoContext, tips: Iterable[str]) -> dict[str, datetime]:
    objects = read_objects(
        context.runner,
        tips,
        context.object_format,
        keep=COMMIT_HEADER_BYTES,
        operation=STATUS_OPERATION,
    )
    found: dict[str, datetime] = {}
    for oid, item in objects.items():
        if not item.present:
            continue
        if item.type is not ObjectType.COMMIT:
            raise ParseError("branch tip is not a commit", operation=STATUS_OPERATION)
        found[oid] = _committer_date(item)
    return found


def _resolve_baseline(
    context: RepoContext, snapshot: Snapshot, baseline: BaselineResult | str | None
) -> BaselineResult:
    if isinstance(baseline, BaselineResult):
        return baseline
    return choose_baseline(context, snapshot, baseline)


def _unknown_branch(ref: Ref, tip: str | None, date: datetime | None, gap: Gap) -> BranchStatus:
    return BranchStatus(
        name=ref.name,
        kind=ref.kind,
        tip=tip,
        state=MergeState.UNKNOWN,
        merge_bases=(),
        ahead=None,
        behind=None,
        last_commit_date=date,
        certainty=unknown(gap),
    )


def _branch_entry(
    context: RepoContext,
    ref: Ref,
    base: str,
    *,
    dates: dict[str, datetime],
    shallow: tuple[str, ...],
    gaps: tuple[Gap, ...],
) -> BranchStatus:
    tip = ref.peeled_commit
    if tip is None:
        return BranchStatus(
            name=ref.name,
            kind=ref.kind,
            tip=None,
            state=MergeState.UNKNOWN,
            merge_bases=(),
            ahead=None,
            behind=None,
            last_commit_date=None,
            certainty=unknown(*gaps),
        )
    date = dates.get(tip)
    try:
        merged = _is_ancestor(context, tip, base, STATUS_OPERATION)
        bases = _merge_bases(context, base, tip)
        behind, ahead = _counts(context, base, tip)
    except MissingObjectError as error:
        return _unknown_branch(ref, tip, date, missing_object_gap(ref.name, error.object_id or tip))
    except DamagedObjectError as error:
        return _unknown_branch(ref, tip, date, damaged_object_gap(ref.name, error.object_id or tip))
    certainty: Certainty = COMPLETE
    if shallow:
        gap = shallow_gap(ref.name, *shallow)
        certainty = partial(gap) if merged or bases else unknown(gap)
    return BranchStatus(
        name=ref.name,
        kind=ref.kind,
        tip=tip,
        state=merge_state(merged, certainty),
        merge_bases=bases,
        ahead=ahead,
        behind=behind,
        last_commit_date=date,
        certainty=certainty,
    )


def branch_status(
    context: RepoContext, snapshot: Snapshot, baseline: BaselineResult | str | None
) -> BranchStatusResult:
    chosen = _resolve_baseline(context, snapshot, baseline)
    if chosen.commit is None:
        raise RequestError("the baseline does not point to a commit", operation=STATUS_OPERATION)
    base = chosen.commit
    refs = read_refs(context, snapshot)
    selected = [
        ref
        for ref in refs.refs
        if ref.symbolic_target is None and ref.name.startswith(_BRANCH_PREFIXES)
    ]
    shallow = _shallow_ids(context, snapshot)
    dates = _dates(context, (ref.peeled_commit for ref in selected if ref.peeled_commit))
    entries = tuple(
        _branch_entry(
            context, ref, base, dates=dates, shallow=shallow, gaps=_ref_gaps(refs, ref.name)
        )
        for ref in selected
    )
    certainty = combine(chosen.certainty, refs.certainty, *(e.certainty for e in entries))
    return BranchStatusResult(
        baseline=base,
        branches=entries,
        certainty=certainty,
        warnings=(*chosen.warnings, *_ref_warnings(refs)),
    )


def _containment(
    context: RepoContext,
    ref: Ref,
    commit: str,
    shallow: tuple[str, ...],
    gaps: tuple[Gap, ...],
) -> RefContainment:
    tip = ref.peeled_commit
    if tip is None:
        if ref.target_type is not None and not gaps:
            return RefContainment(ref.name, ref.kind, ContainsAnswer.NO, COMPLETE)
        return RefContainment(ref.name, ref.kind, ContainsAnswer.UNKNOWN, unknown(*gaps))
    try:
        found = _is_ancestor(context, commit, tip, CONTAINING_OPERATION)
    except MissingObjectError as error:
        certainty = unknown(missing_object_gap(ref.name, error.object_id or tip))
        return RefContainment(ref.name, ref.kind, ContainsAnswer.UNKNOWN, certainty)
    except DamagedObjectError as error:
        certainty = unknown(damaged_object_gap(ref.name, error.object_id or tip))
        return RefContainment(ref.name, ref.kind, ContainsAnswer.UNKNOWN, certainty)
    result: Certainty = COMPLETE
    if shallow and not found:
        result = unknown(shallow_gap(ref.name, *shallow))
    return RefContainment(ref.name, ref.kind, contains_answer(found, result), result)


def refs_containing(context: RepoContext, snapshot: Snapshot, commit: str) -> RefsContainingResult:
    check_object_id(commit, context.object_format)
    info = batch_check(
        context.runner, [commit], context.object_format, operation=CONTAINING_OPERATION
    )[commit]
    refs = read_refs(context, snapshot)
    selected = [ref for ref in refs.refs if ref.symbolic_target is None or ref.kind is RefKind.HEAD]
    warnings = _ref_warnings(refs)
    if not info.present:
        gap = missing_object_gap(commit, commit)
        missing = tuple(
            RefContainment(ref.name, ref.kind, ContainsAnswer.UNKNOWN, unknown(gap))
            for ref in selected
        )
        notice = ReaderWarning(
            WarningCode.REFERENCED_COMMIT_NOT_AVAILABLE,
            "the commit is not available here",
            commit,
        )
        return RefsContainingResult(
            commit=commit,
            refs=missing,
            certainty=combine(unknown(gap), refs.certainty),
            warnings=(notice, *warnings),
        )
    if info.type is not ObjectType.COMMIT:
        raise RequestError("the object is not a commit", operation=CONTAINING_OPERATION)
    shallow = _shallow_ids(context, snapshot)
    entries = tuple(
        _containment(context, ref, commit, shallow, _ref_gaps(refs, ref.name)) for ref in selected
    )
    return RefsContainingResult(
        commit=commit,
        refs=entries,
        certainty=combine(refs.certainty, *(e.certainty for e in entries)),
        warnings=warnings,
    )
