from __future__ import annotations

from dataclasses import dataclass, field

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    FullReadReason,
    Gap,
    HeadChange,
    ReaderWarning,
    Ref,
    RefChange,
    RefChangeKind,
    RefChanges,
    RefKind,
    RefsResult,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._git_input import revision_lines
from git_repository_historian.reader._refs import reachable_tips, read_refs
from git_repository_historian.reader._repo_state import boundary_parents
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    is_complete,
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
from git_repository_historian.reader.git import cmd_merge_base_is_ancestor, cmd_rev_list

OPERATION = "ref changes"

_ORDER = (
    FullReadReason.OBJECT_FORMAT_CHANGED,
    FullReadReason.SHALLOW_BOUNDARY_CHANGED,
    FullReadReason.OLD_POSITION_MISSING,
    FullReadReason.COMPARISON_FAILED,
    FullReadReason.HISTORY_INCOMPLETE,
)


@dataclass
class _State:
    reasons: set[FullReadReason] = field(default_factory=set)
    gaps: list[Gap] = field(default_factory=list)

    def reason(self) -> FullReadReason | None:
        for candidate in _ORDER:
            if candidate in self.reasons:
                return candidate
        return None

    def failed(self, error: MissingObjectError | DamagedObjectError, affected: str) -> None:
        self.reasons.add(FullReadReason.COMPARISON_FAILED)
        ids = () if error.object_id is None else (error.object_id,)
        if isinstance(error, MissingObjectError):
            self.gaps.append(missing_object_gap(affected, *ids))
        else:
            self.gaps.append(damaged_object_gap(affected, *ids))


def ref_changes(context: RepoContext, since: Snapshot, snapshot: Snapshot) -> RefChanges:
    if not isinstance(since, Snapshot):
        raise RequestError("a snapshot from this reader is required", operation=OPERATION)
    mailmap_changed = since.mailmap_blob != snapshot.mailmap_blob
    warnings: list[ReaderWarning] = []
    if mailmap_changed:
        warnings.append(
            ReaderWarning(
                WarningCode.MAILMAP_CHANGED,
                "the mailmap changed since the earlier snapshot; corrected names may be outdated",
            )
        )
    head_change = HeadChange(since.head, snapshot.head) if since.head != snapshot.head else None
    if since.object_format is not snapshot.object_format:
        return RefChanges(
            changes=(),
            head_change=head_change,
            newly_reachable=(),
            newly_unreachable=(),
            full_read_required=FullReadReason.OBJECT_FORMAT_CHANGED,
            mailmap_changed=mailmap_changed,
            certainty=unknown(),
            warnings=tuple(warnings),
        )
    state = _State()
    if set(since.shallow_boundary) != set(snapshot.shallow_boundary):
        state.reasons.add(FullReadReason.SHALLOW_BOUNDARY_CHANGED)
    old_refs = read_refs(context, since)
    new_refs = read_refs(context, snapshot)
    warnings.extend(old_refs.warnings)
    warnings.extend(new_refs.warnings)
    missing_old = [r for r in old_refs.refs if r.target is not None and r.target_type is None]
    if missing_old:
        state.reasons.add(FullReadReason.OLD_POSITION_MISSING)
    _history_gaps(
        context, (since.shallow_boundary, snapshot.shallow_boundary), (old_refs, new_refs), state
    )
    changes = _compare(context, old_refs, new_refs, state)
    old_tips = reachable_tips(old_refs)
    new_tips = reachable_tips(new_refs)
    newly_reachable: tuple[str, ...] = ()
    if state.reason() in (None, FullReadReason.HISTORY_INCOMPLETE):
        newly_reachable = _rev_list(context, new_tips, old_tips, state, "newly reachable commits")
    newly_unreachable: tuple[str, ...] = ()
    if state.reason() is None:
        newly_unreachable = _rev_list(
            context, old_tips, new_tips, state, "newly unreachable commits"
        )
    reason = state.reason()
    if reason is not None and reason is not FullReadReason.HISTORY_INCOMPLETE:
        newly_reachable = ()
        newly_unreachable = ()
    return RefChanges(
        changes=changes,
        head_change=head_change,
        newly_reachable=newly_reachable,
        newly_unreachable=newly_unreachable,
        full_read_required=reason,
        mailmap_changed=mailmap_changed,
        certainty=_certainty(reason, state),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _certainty(reason: FullReadReason | None, state: _State) -> Certainty:
    if reason is None:
        return COMPLETE
    if reason is FullReadReason.HISTORY_INCOMPLETE:
        return partial(*state.gaps)
    return unknown(*state.gaps)


def _history_gaps(
    context: RepoContext,
    boundary_pair: tuple[tuple[str, ...], tuple[str, ...]],
    refs_pair: tuple[RefsResult, RefsResult],
    state: _State,
) -> None:
    boundaries = dict.fromkeys(boundary_pair)
    incomplete = False
    for boundary in boundaries:
        parents = boundary_parents(context, boundary)
        if parents.missing_parents:
            incomplete = True
            state.gaps.append(
                shallow_gap("history before the shallow boundary", *parents.missing_parents)
            )
        if parents.missing_boundary:
            incomplete = True
            state.gaps.append(
                missing_object_gap("shallow boundary commits", *parents.missing_boundary)
            )
    for refs in refs_pair:
        if not is_complete(refs.certainty):
            incomplete = True
            state.gaps.extend(refs.certainty.reasons)
    if incomplete:
        state.reasons.add(FullReadReason.HISTORY_INCOMPLETE)


def _change(ref: Ref, kind: RefChangeKind, old: str | None, new: str | None) -> RefChange:
    return RefChange(ref.name, ref.kind, kind, old, new, ref.name_raw)


def _compare(
    context: RepoContext, old_refs: RefsResult, new_refs: RefsResult, state: _State
) -> tuple[RefChange, ...]:
    old = {r.name_bytes: r for r in old_refs.refs if r.kind is not RefKind.HEAD}
    new = {r.name_bytes: r for r in new_refs.refs if r.kind is not RefKind.HEAD}
    changes: list[RefChange] = []
    for key in sorted(old.keys() | new.keys()):
        before = old.get(key)
        after = new.get(key)
        if before is None and after is not None:
            changes.append(_change(after, RefChangeKind.ADDED, None, after.target))
        elif after is None and before is not None:
            changes.append(_change(before, RefChangeKind.DELETED, before.target, None))
        elif before is not None and after is not None and before.target != after.target:
            kind = _movement(context, before, after, state)
            changes.append(_change(after, kind, before.target, after.target))
    return tuple(changes)


def _movement(context: RepoContext, before: Ref, after: Ref, state: _State) -> RefChangeKind:
    old_commit = before.peeled_commit
    new_commit = after.peeled_commit
    if old_commit is None or new_commit is None:
        return RefChangeKind.REWRITTEN
    operation = f"{OPERATION}: ancestry"
    try:
        result = run_checked(
            context.runner,
            cmd_merge_base_is_ancestor(old_commit, new_commit),
            operation=operation,
            fmt=context.object_format,
            needed=(old_commit, new_commit),
            accept=(0, 1),
        )
    except (MissingObjectError, DamagedObjectError) as error:
        state.failed(error, after.name)
        return RefChangeKind.REWRITTEN
    return RefChangeKind.MOVED if result.returncode == 0 else RefChangeKind.REWRITTEN


def _rev_list(
    context: RepoContext,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    state: _State,
    affected: str,
) -> tuple[str, ...]:
    if not include:
        return ()
    fmt = context.object_format
    operation = f"{OPERATION}: {affected}"
    found: list[str] = []
    buffer = b""
    with context.runner.stream(
        cmd_rev_list(), operation=operation, stdin=[revision_lines(include, fmt, exclude)]
    ) as stream:
        for chunk in stream:
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            found.extend(_parse_id(line, fmt.hex_length, operation) for line in lines)
        returncode = stream.returncode
        stderr = stream.stderr
    if returncode != 0:
        error = classify_failure(
            context.runner,
            operation=operation,
            returncode=returncode,
            stderr=stderr,
            fmt=fmt,
            needed=(*include, *exclude),
        )
        if isinstance(error, (MissingObjectError, DamagedObjectError)):
            state.failed(error, affected)
            return ()
        raise error
    if buffer:
        raise ParseError("unexpected commit list from Git", operation=operation)
    return tuple(found)


def _parse_id(line: bytes, length: int, operation: str) -> str:
    if len(line) != length or not all(c in b"0123456789abcdef" for c in line):
        raise ParseError("unexpected commit list from Git", operation=operation)
    return line.decode("ascii")
