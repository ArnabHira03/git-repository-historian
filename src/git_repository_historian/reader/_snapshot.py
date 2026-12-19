from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from git_repository_historian.models import (
    COMPLETE,
    Gap,
    HeadState,
    ObjectFormat,
    ObjectType,
    ReaderWarning,
    RefKind,
    RefPosition,
    Snapshot,
    WarningCode,
    decode_text,
)
from git_repository_historian.reader._batch import ObjectInfo, batch_check
from git_repository_historian.reader._context import RepoContext, read_shallow_file
from git_repository_historian.reader._failures import run_checked
from git_repository_historian.reader.arguments import is_object_id_bytes
from git_repository_historian.reader.coverage import missing_object_gap, with_gaps
from git_repository_historian.reader.errors import (
    ParseError,
    RepositoryChangedError,
    RepositoryError,
    RequestError,
)
from git_repository_historian.reader.git import (
    cmd_ls_tree_entry,
    cmd_snapshot_refs,
    cmd_symbolic_ref_head,
)

T = TypeVar("T")

OPERATION = "snapshot"
MAILMAP_PATH = b".mailmap"
REGULAR_MODES = frozenset({b"100644", b"100755"})
LINK_MODE = b"120000"
KEPT_PREFIXES: tuple[tuple[bytes, RefKind], ...] = (
    (b"refs/heads/", RefKind.BRANCH),
    (b"refs/remotes/", RefKind.REMOTE_BRANCH),
    (b"refs/tags/", RefKind.TAG),
)
REPLACE_PREFIX = b"refs/replace/"


@dataclass(frozen=True, slots=True)
class RawRefs:
    listing: bytes
    head_symbolic: bytes | None
    shallow: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SnapshotRead:
    snapshot: Snapshot
    replace_refs: bool
    types: dict[str, ObjectInfo]
    gaps: tuple[Gap, ...]


def read_stable(read: Callable[[], T], attempts: int, *, operation: str = OPERATION) -> T:
    if attempts < 2:
        raise RequestError("snapshot needs at least two reads", operation=operation)
    previous = read()
    for _ in range(attempts - 1):
        current = read()
        if current == previous:
            return current
        previous = current
    raise RepositoryChangedError(
        f"the repository kept changing during {attempts} reads; try again when it is idle",
        operation=operation,
    )


def read_raw(context: RepoContext) -> RawRefs:
    fmt = context.object_format
    listing = run_checked(context.runner, cmd_snapshot_refs(), operation=OPERATION, fmt=fmt)
    head_symbolic: bytes | None = None
    if not any(line.startswith(b"HEAD\0") for line in listing.stdout.split(b"\n")):
        result = run_checked(
            context.runner,
            cmd_symbolic_ref_head(),
            operation=OPERATION,
            fmt=fmt,
            accept=(0, 1),
        )
        head_symbolic = result.stdout.strip() if result.ok else b""
    return RawRefs(listing.stdout, head_symbolic, read_shallow_file(context))


def _oid(raw: bytes, fmt: ObjectFormat) -> str | None:
    if not raw:
        return None
    if len(raw) != fmt.hex_length or not is_object_id_bytes(raw):
        raise ParseError("reference listing has an invalid object ID", operation=OPERATION)
    return raw.decode("ascii")


def _name(raw: bytes, warnings: list[ReaderWarning]) -> tuple[str, bytes | None]:
    text, altered = decode_text(raw)
    if altered:
        warnings.append(
            ReaderWarning(
                WarningCode.TEXT_DECODED_WITH_REPLACEMENT,
                f"reference name is not valid UTF-8 and was decoded with replacement: {text}",
            )
        )
    return text, raw if altered else None


def parse_listing(
    raw: RawRefs, fmt: ObjectFormat
) -> tuple[HeadState, tuple[RefPosition, ...], bool, tuple[ReaderWarning, ...]]:
    warnings: list[ReaderWarning] = []
    positions: list[RefPosition] = []
    head: HeadState | None = None
    replace_refs = False
    for line in raw.listing.split(b"\n"):
        if not line:
            continue
        parts = line.split(b"\0")
        if len(parts) != 3:
            raise ParseError("reference listing has an unexpected form", operation=OPERATION)
        name_raw, oid_raw, symref_raw = parts
        if name_raw.startswith(REPLACE_PREFIX):
            replace_refs = True
            continue
        oid = _oid(oid_raw, fmt)
        symref, symref_kept = _name(symref_raw, warnings) if symref_raw else (None, None)
        if name_raw == b"HEAD":
            detached = symref is None and oid is not None
            head = HeadState(oid, symref, detached, symref_kept)
            if oid is not None:
                positions.append(RefPosition("HEAD", RefKind.HEAD, oid, symref, None, symref_kept))
            continue
        kind = next((k for prefix, k in KEPT_PREFIXES if name_raw.startswith(prefix)), None)
        if kind is None:
            continue
        name, name_kept = _name(name_raw, warnings)
        positions.append(RefPosition(name, kind, oid, symref, name_kept, symref_kept))
    if head is None:
        symbolic, kept = _name(raw.head_symbolic, warnings) if raw.head_symbolic else (None, None)
        head = HeadState(None, symbolic, False, kept)
    return head, tuple(positions), replace_refs, tuple(warnings)


def _mailmap(
    context: RepoContext, head: HeadState, types: dict[str, ObjectInfo]
) -> tuple[str | None, tuple[ReaderWarning, ...]]:
    if head.sha is None:
        return None, ()
    info = types.get(head.sha)
    if info is None or info.type is not ObjectType.COMMIT:
        return None, ()
    operation = "read .mailmap"

    def ignored(reason: str) -> tuple[str | None, tuple[ReaderWarning, ...]]:
        return None, (ReaderWarning(WarningCode.MAILMAP_IGNORED, f".mailmap {reason}"),)

    result = context.runner.run(cmd_ls_tree_entry(head.sha, MAILMAP_PATH), operation=operation)
    if not result.ok:
        return ignored("could not be looked up at HEAD; names are not corrected")
    if not result.stdout:
        return None, ()
    entry = result.stdout.rstrip(b"\0")
    meta, _, path = entry.partition(b"\t")
    fields = meta.split()
    if path != MAILMAP_PATH or len(fields) != 4:
        raise ParseError("unexpected tree entry for .mailmap", operation=operation)
    mode, kind, oid_raw, size_raw = fields
    if mode == LINK_MODE:
        return ignored("is a link and is never used")
    if kind != b"blob" or mode not in REGULAR_MODES:
        return ignored("is not a regular file and is not used")
    oid = _oid(oid_raw, context.object_format)
    assert oid is not None
    if not size_raw.isdigit():
        raise ParseError("unexpected size for .mailmap", operation=operation)
    if int(size_raw) > context.limits.small_file_bytes:
        return ignored(f"is larger than {context.limits.small_file_bytes} bytes and is ignored")
    found = batch_check(context.runner, [oid], context.object_format, operation=operation)
    if not found[oid].present:
        return ignored("content is not available in this clone; names are not corrected")
    return oid, ()


def take_snapshot(
    context: RepoContext,
    *,
    reader: Callable[[], RawRefs] | None = None,
) -> SnapshotRead:
    fmt = context.object_format
    raw = read_stable(reader or (lambda: read_raw(context)), context.limits.snapshot_attempts)
    head, positions, replace_refs, warnings = parse_listing(raw, fmt)
    targets = [p.target for p in positions if p.target is not None]
    types = batch_check(context.runner, targets, fmt, operation=OPERATION)
    gaps: list[Gap] = []
    notes = list(warnings)
    for position in positions:
        if position.target is not None and not types[position.target].present:
            gaps.append(missing_object_gap(position.name, position.target))
            notes.append(
                ReaderWarning(
                    WarningCode.UNREADABLE_REF_TARGET,
                    f"{position.name} points to an object that is not readable",
                    position.target,
                )
            )
    if targets and not any(info.present for info in types.values()):
        raise RepositoryError(
            "no object is readable from any reference; the repository is unusable",
            operation=OPERATION,
        )
    mailmap, mailmap_notes = _mailmap(context, head, types)
    notes.extend(mailmap_notes)
    snapshot = Snapshot(
        object_format=fmt,
        head=head,
        refs=positions,
        shallow_boundary=raw.shallow,
        mailmap_blob=mailmap,
        certainty=with_gaps(COMPLETE, *gaps),
        warnings=tuple(notes),
    )
    return SnapshotRead(snapshot, replace_refs, types, tuple(gaps))


def check_snapshot(context: RepoContext, snapshot: Snapshot, *, operation: str) -> None:
    if not isinstance(snapshot, Snapshot):
        raise RequestError("a snapshot from this reader is required", operation=operation)
    if snapshot.object_format is not context.object_format:
        raise RequestError("snapshot belongs to a different object format", operation=operation)


def check_shallow_unchanged(context: RepoContext, snapshot: Snapshot, *, operation: str) -> None:
    if read_shallow_file(context) != snapshot.shallow_boundary:
        raise RepositoryChangedError(
            "the shallow boundary changed since the snapshot; take a new snapshot",
            operation=operation,
        )
