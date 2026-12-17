from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from git_repository_historian.models import (
    COMPLETE,
    BaselineReason,
    BaselineResult,
    BaselineStaleness,
    Certainty,
    ReaderWarning,
    RefKind,
    RefPosition,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import run_checked
from git_repository_historian.reader._refs import peel_targets
from git_repository_historian.reader.arguments import (
    HEX_DIGITS,
    check_revision_text,
    is_object_id_bytes,
    split_revision,
)
from git_repository_historian.reader.coverage import is_complete, missing_object_gap, unknown
from git_repository_historian.reader.errors import (
    AmbiguousRevisionError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.git import (
    cmd_reflog_latest,
    cmd_resolve_commit,
)

OPERATION = "baseline"
PREFERRED_REMOTE = "origin"
DEFAULT_NAMES = ("refs/heads/main", "refs/heads/master")
REMOTE_DEFAULT_NAMES = ("main", "master")
MIN_ABBREV = 4
REFLOG_TIME = re.compile(rb"@\{(\d+)\}$")


@dataclass(frozen=True, slots=True)
class Candidate:
    name: str | None
    kind: RefKind | None
    target: str | None
    reason: BaselineReason
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class Resolved:
    commit: str | None
    certainty: Certainty


def dwim_names(name: str) -> tuple[str, ...]:
    return (
        f"refs/{name}",
        f"refs/tags/{name}",
        f"refs/heads/{name}",
        f"refs/remotes/{name}",
        f"refs/remotes/{name}/HEAD",
    )


def _positions(snapshot: Snapshot) -> dict[str, RefPosition]:
    return {p.name: p for p in snapshot.refs}


def _head_candidate(snapshot: Snapshot, reason: BaselineReason) -> Candidate:
    head = snapshot.head
    warnings: tuple[ReaderWarning, ...] = ()
    if reason is BaselineReason.HEAD_FALLBACK:
        warnings = (
            ReaderWarning(
                WarningCode.BASELINE_FALLBACK_HEAD,
                "no caller choice, remote default, main or master was found; using HEAD",
            ),
        )
    return Candidate(head.symbolic_target, RefKind.HEAD, head.sha, reason, warnings)


def _position_candidate(position: RefPosition, reason: BaselineReason) -> Candidate:
    return Candidate(position.name, position.kind, position.target, reason)


def resolve_revision(context: RepoContext, name: str) -> str:
    text = check_revision_text(name)
    fmt = context.object_format
    result = run_checked(
        context.runner,
        cmd_resolve_commit(text),
        operation=OPERATION,
        fmt=fmt,
        accept=(0, 1, 128),
    )
    output = result.stdout
    if not result.ok or not output.endswith(b"\n") or output.count(b"\n") != 1:
        raise RequestError("revision does not name a commit in this clone", operation=OPERATION)
    value = output[:-1]
    if len(value) != fmt.hex_length or not is_object_id_bytes(value):
        raise RequestError("revision did not resolve to one full commit ID", operation=OPERATION)
    return value.decode("ascii")


def _is_hex(text: str, minimum: int, maximum: int) -> bool:
    return minimum <= len(text) <= maximum and HEX_DIGITS.issuperset(text)


def _snapshot_start(snapshot: Snapshot, base: str) -> Candidate | None:
    positions = _positions(snapshot)
    if base.startswith("refs/"):
        position = positions.get(base)
        return None if position is None else _position_candidate(position, BaselineReason.CALLER)
    matches = [positions[n] for n in dwim_names(base) if n in positions]
    if len(matches) > 1:
        found = ", ".join(m.name for m in matches)
        raise AmbiguousRevisionError(
            f"name '{base}' matches several references ({found}); use a full name",
            operation=OPERATION,
        )
    if matches:
        return _position_candidate(matches[0], BaselineReason.CALLER)
    return None


def _expand_abbreviation(context: RepoContext, prefix: str) -> str:
    commit = resolve_revision(context, prefix)
    if not commit.startswith(prefix):
        raise RequestError(
            f"'{prefix}' is not an abbreviated commit ID in this clone", operation=OPERATION
        )
    return commit


def caller_candidate(context: RepoContext, snapshot: Snapshot, name: str) -> Candidate:
    base, steps = split_revision(name)
    hex_length = context.object_format.hex_length
    start: Candidate | None = None
    object_id: str | None = None
    if base == "HEAD":
        start = _head_candidate(snapshot, BaselineReason.CALLER)
    elif _is_hex(base, hex_length, hex_length):
        object_id = base
    else:
        start = _snapshot_start(snapshot, base)
        if start is None:
            if not base.startswith("refs/") and _is_hex(base, MIN_ABBREV, hex_length):
                object_id = _expand_abbreviation(context, base)
            else:
                raise RequestError(f"name '{base}' is not in the snapshot", operation=OPERATION)
    if start is not None and not steps:
        return start
    if start is not None:
        if start.target is None:
            raise RequestError(f"name '{base}' has no target in the snapshot", operation=OPERATION)
        object_id = start.target
    commit = resolve_revision(context, f"{object_id}{steps}")
    return Candidate(None, None, commit, BaselineReason.CALLER)


def remote_default_candidate(snapshot: Snapshot) -> Candidate | None:
    positions = _positions(snapshot)
    defaults: dict[str, RefPosition] = {}
    for position in snapshot.refs:
        if position.kind is not RefKind.REMOTE_BRANCH or not position.name.endswith("/HEAD"):
            continue
        remote = position.name[len("refs/remotes/") : -len("/HEAD")]
        target_name = position.symbolic_target
        if not remote or target_name is None:
            continue
        target = positions.get(target_name)
        if target is None:
            continue
        defaults[remote] = target
    if not defaults:
        return None
    if PREFERRED_REMOTE in defaults:
        return _position_candidate(defaults[PREFERRED_REMOTE], BaselineReason.REMOTE_DEFAULT)
    chosen = sorted(defaults)[0]
    warnings: tuple[ReaderWarning, ...] = ()
    if len(defaults) > 1:
        names = ", ".join(sorted(defaults))
        warnings = (
            ReaderWarning(
                WarningCode.BASELINE_AMBIGUOUS_REMOTE,
                f"several remotes have a default branch ({names}) and none is origin; "
                f"using {chosen}",
            ),
        )
    base = _position_candidate(defaults[chosen], BaselineReason.REMOTE_DEFAULT)
    return Candidate(base.name, base.kind, base.target, base.reason, warnings)


def main_or_master_candidate(snapshot: Snapshot) -> Candidate | None:
    positions = _positions(snapshot)
    for name in DEFAULT_NAMES:
        if name in positions:
            return _position_candidate(positions[name], BaselineReason.MAIN_OR_MASTER)
    for short in REMOTE_DEFAULT_NAMES:
        name = f"refs/remotes/{PREFERRED_REMOTE}/{short}"
        if name in positions:
            return _position_candidate(positions[name], BaselineReason.MAIN_OR_MASTER)
    return None


def peel_to_commit(context: RepoContext, target: str | None, affected: str) -> Resolved:
    if target is None:
        return Resolved(None, COMPLETE)
    types, _, peeled = peel_targets(context, [(target, affected)])
    if not types[target].present:
        return Resolved(None, unknown(missing_object_gap(affected, target)))
    result = peeled[target]
    if result.missing is not None:
        return Resolved(None, unknown(missing_object_gap(affected, result.missing)))
    return Resolved(result.commit, COMPLETE)


def last_update(context: RepoContext, refname: str) -> datetime | None:
    operation = "baseline reflog"
    try:
        command = cmd_reflog_latest(refname)
    except RequestError:
        return None
    result = context.runner.run(command, operation=operation)
    if not result.ok or not result.stdout.strip():
        return None
    fields = result.stdout.split(b"\n", 1)[0].split(b"\0")
    if len(fields) < 2:
        raise ParseError("unexpected reflog entry", operation=operation)
    match = REFLOG_TIME.search(fields[1])
    if match is None:
        return None
    return datetime.fromtimestamp(int(match.group(1)), tz=UTC)


def choose_baseline(context: RepoContext, snapshot: Snapshot, name: str | None) -> BaselineResult:
    candidate: Candidate | None
    if name is not None:
        candidate = caller_candidate(context, snapshot, name)
    else:
        candidate = remote_default_candidate(snapshot) or main_or_master_candidate(snapshot)
        if candidate is None:
            candidate = _head_candidate(snapshot, BaselineReason.HEAD_FALLBACK)
    affected = candidate.name or "HEAD"
    resolved = peel_to_commit(context, candidate.target, affected)
    if (
        name is not None
        and candidate.target is not None
        and resolved.commit is None
        and is_complete(resolved.certainty)
    ):
        raise RequestError("the chosen reference does not point to a commit", operation=OPERATION)
    warnings = list(candidate.warnings)
    staleness = BaselineStaleness.LOCAL
    updated: datetime | None = None
    if candidate.kind is RefKind.REMOTE_BRANCH and candidate.name is not None:
        updated = last_update(context, candidate.name)
        staleness = (
            BaselineStaleness.POSSIBLY_OUTDATED
            if updated is not None
            else BaselineStaleness.UPDATE_TIME_UNKNOWN
        )
        when = updated.isoformat() if updated is not None else "unknown"
        warnings.append(
            ReaderWarning(
                WarningCode.BASELINE_POSSIBLY_OUTDATED,
                f"baseline {candidate.name} is a remote-tracking branch and may be out of "
                f"date; last local update: {when}",
            )
        )
    return BaselineResult(
        branch=candidate.name,
        kind=candidate.kind,
        commit=resolved.commit,
        reason=candidate.reason,
        staleness=staleness,
        last_updated=updated,
        certainty=resolved.certainty,
        warnings=tuple(warnings),
    )


def resolve_in_snapshot(
    context: RepoContext, snapshot: Snapshot, revision: str, *, operation: str
) -> str:
    candidate = caller_candidate(context, snapshot, revision)
    resolved = peel_to_commit(context, candidate.target, candidate.name or revision)
    if resolved.commit is not None:
        return resolved.commit
    if candidate.target is not None and is_complete(resolved.certainty):
        raise RequestError("the revision does not point to a commit", operation=operation)
    raise MissingObjectError(
        "the revision's commit is not available here",
        operation=operation,
        object_id=candidate.target,
    )
