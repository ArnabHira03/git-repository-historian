from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass

from git_repository_historian.models import (
    COMPLETE,
    CloneState,
    Gap,
    InspectResult,
    ObjectType,
    ReaderWarning,
    WarningCode,
)
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._context import (
    RepoContext,
    read_config_entries,
    read_shallow_file,
)
from git_repository_historian.reader._failures import run_checked
from git_repository_historian.reader._objects import ObjectData, header_lines, read_objects
from git_repository_historian.reader._snapshot import RawRefs, SnapshotRead, take_snapshot
from git_repository_historian.reader.arguments import is_object_id_bytes
from git_repository_historian.reader.coverage import (
    branches_not_fetched_gap,
    has_remotes,
    merge_gaps,
    missing_object_gap,
    partial_clone_configured,
    shallow_gap,
    single_branch_state,
    with_gaps,
)
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.git import RevParseQuery, cmd_rev_parse_query

OPERATION = "inspect"
COMMIT_HEADER_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class CloneSignals:
    shallow: bool
    shallow_boundary: tuple[str, ...]
    partial_settings: bool
    promisor_packs: bool
    single_branch: bool | None
    remotes: bool
    grafts: bool

    @property
    def partial(self) -> bool:
        return self.partial_settings or self.promisor_packs


NO_SIGNALS = CloneSignals(
    shallow=False,
    shallow_boundary=(),
    partial_settings=False,
    promisor_packs=False,
    single_branch=False,
    remotes=False,
    grafts=False,
)


@dataclass(frozen=True, slots=True)
class BoundaryParents:
    missing_parents: tuple[str, ...]
    missing_boundary: tuple[str, ...]


def has_promisor_packs(context: RepoContext) -> bool:
    for folder in context.report.object_dirs:
        try:
            with os.scandir(folder / "pack") as entries:
                if any(entry.name.endswith(".promisor") for entry in entries):
                    return True
        except OSError:
            continue
    return False


def is_shallow(context: RepoContext) -> bool:
    result = run_checked(
        context.runner,
        cmd_rev_parse_query(RevParseQuery.IS_SHALLOW),
        operation=OPERATION,
        fmt=context.object_format,
    )
    text = result.stdout.strip()
    if text not in (b"true", b"false"):
        raise ParseError("unexpected shallow state from Git", operation=OPERATION)
    return text == b"true"


def detect_clone(
    context: RepoContext, shallow_boundary: tuple[str, ...] | None = None
) -> CloneSignals:
    entries = read_config_entries(context)
    boundary = read_shallow_file(context) if shallow_boundary is None else shallow_boundary
    grafts = os.path.lexists(context.report.common_dir / "info" / "grafts")
    return CloneSignals(
        shallow=is_shallow(context) or bool(boundary),
        shallow_boundary=boundary,
        partial_settings=partial_clone_configured(entries),
        promisor_packs=has_promisor_packs(context),
        single_branch=single_branch_state(entries),
        remotes=has_remotes(entries),
        grafts=grafts,
    )


def commit_parents(item: ObjectData, *, operation: str) -> tuple[str, ...]:
    parsed = header_lines(item.data)
    if parsed is not None:
        lines = parsed[0]
    elif item.complete:
        lines = item.data.split(b"\n")
    else:
        raise ParseError("commit header is incomplete", operation=operation)
    parents: list[str] = []
    for line in lines:
        if line.startswith(b"parent "):
            value = line[7:]
            if not is_object_id_bytes(value):
                raise ParseError("commit names an invalid parent", operation=operation)
            parents.append(value.decode("ascii"))
    return tuple(parents)


def boundary_parents(context: RepoContext, boundary: tuple[str, ...]) -> BoundaryParents:
    if not boundary:
        return BoundaryParents((), ())
    operation = "read shallow boundary parents"
    fmt = context.object_format
    objects = read_objects(
        context.runner, boundary, fmt, keep=COMMIT_HEADER_BYTES, operation=operation
    )
    parents: list[str] = []
    missing_boundary: list[str] = []
    for oid in boundary:
        item = objects[oid]
        if not item.present:
            missing_boundary.append(oid)
            continue
        if item.type is not ObjectType.COMMIT:
            raise ParseError(
                "shallow boundary names an object that is not a commit", operation=operation
            )
        parents.extend(commit_parents(item, operation=operation))
    infos = batch_check(context.runner, parents, fmt, operation=operation)
    missing = tuple(dict.fromkeys(p for p in parents if not infos[p].present))
    return BoundaryParents(missing, tuple(missing_boundary))


def clone_warnings(signals: CloneSignals, replace_refs: bool = False) -> tuple[ReaderWarning, ...]:
    warnings: list[ReaderWarning] = []
    if signals.shallow:
        warnings.append(
            ReaderWarning(
                WarningCode.SHALLOW_CLONE,
                "shallow clone: history before the shallow boundary is not in this clone",
            )
        )
    if signals.partial:
        sources = []
        if signals.partial_settings:
            sources.append("promisor settings")
        if signals.promisor_packs:
            sources.append(".promisor pack files")
        warnings.append(
            ReaderWarning(
                WarningCode.PARTIAL_CLONE,
                "partial clone (" + ", ".join(sources) + "): file content or folder data "
                "may be missing and is never fetched",
            )
        )
    if signals.single_branch is True:
        warnings.append(
            ReaderWarning(
                WarningCode.SINGLE_BRANCH_CLONE,
                "fetch settings do not cover every branch; other branches may not be here",
            )
        )
    elif signals.single_branch is None and signals.remotes:
        warnings.append(
            ReaderWarning(
                WarningCode.SINGLE_BRANCH_UNKNOWN,
                "remotes have no fetch settings; whether every branch was fetched is unknown",
            )
        )
    if replace_refs:
        warnings.append(
            ReaderWarning(
                WarningCode.REPLACE_REFS_PRESENT,
                "replacement references exist; they are ignored here, so other Git tools "
                "may show a different history",
            )
        )
    if signals.grafts:
        warnings.append(
            ReaderWarning(
                WarningCode.GRAFTS_PRESENT,
                "info/grafts exists; it is ignored here, so other Git tools may show a "
                "different history",
            )
        )
    return tuple(warnings)


def clone_gaps(signals: CloneSignals, parents: BoundaryParents) -> tuple[Gap, ...]:
    gaps: list[Gap] = []
    if parents.missing_parents:
        gaps.append(shallow_gap("history before the shallow boundary", *parents.missing_parents))
    if parents.missing_boundary:
        gaps.append(missing_object_gap("shallow boundary commits", *parents.missing_boundary))
    if signals.single_branch is True:
        gaps.append(branches_not_fetched_gap("branches outside the fetch settings"))
    return tuple(gaps)


def inspect_repository(
    context: RepoContext, *, reader: Callable[[], RawRefs] | None = None
) -> tuple[InspectResult, SnapshotRead]:
    read = take_snapshot(context, reader=reader)
    snapshot = read.snapshot
    signals = detect_clone(context, snapshot.shallow_boundary)
    parents = boundary_parents(context, signals.shallow_boundary)
    targets = [p.target for p in snapshot.refs if p.target is not None]
    state = CloneState(
        bare=context.bare,
        shallow=signals.shallow,
        partial=signals.partial,
        single_branch=signals.single_branch,
        empty=not targets and snapshot.head.sha is None,
    )
    gaps = merge_gaps(read.gaps, clone_gaps(signals, parents))
    warnings = (*snapshot.warnings, *clone_warnings(signals, read.replace_refs))
    result = InspectResult(
        git_version=context.git.version,
        object_format=context.object_format,
        state=state,
        gaps=gaps,
        warnings=warnings,
        certainty=with_gaps(COMPLETE, *gaps),
    )
    return result, read
