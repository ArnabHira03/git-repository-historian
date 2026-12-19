from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    Gap,
    LimitKind,
    LimitRecord,
    Message,
    ObjectFormat,
    ObjectType,
    ReaderWarning,
    Ref,
    RefsResult,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader._batch import ObjectInfo, batch_check
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure
from git_repository_historian.reader._objects import ObjectData, header_lines, read_objects
from git_repository_historian.reader.arguments import is_object_id_bytes
from git_repository_historian.reader.coverage import missing_object_gap, with_gaps
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.git import (
    GitRunner,
    cmd_rev_list,
    revision_lines,
)

OPERATION = "refs"
MAX_TAG_DEPTH = 32
TAG_HEADER_ROOM = 64 * 1024
_TYPES = {member.value.encode(): member for member in ObjectType}


@dataclass(frozen=True, slots=True)
class ParsedTag:
    target: str
    target_type: ObjectType
    message: Message


@dataclass(frozen=True, slots=True)
class CommitCount:
    count: int
    tips: tuple[str, ...]
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


def decode_message(raw: bytes, *, truncated: bool) -> tuple[str, bool]:
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError as error:
        if truncated and error.start >= len(raw) - 3 and error.reason == "unexpected end of data":
            return raw[: error.start].decode("utf-8"), False
        return raw.decode("utf-8", errors="replace"), True


def build_message(raw: bytes, original_size: int, cap: int, affected: str) -> Message:
    if original_size > cap:
        kept = raw[:cap]
        text, altered = decode_message(kept, truncated=True)
        limit = LimitRecord(LimitKind.MESSAGE_SIZE, cap, affected)
        return Message(text, altered, limit, original_size)
    text, altered = decode_message(raw, truncated=False)
    return Message(text, altered, None, original_size)


def parse_tag(item: ObjectData, cap: int, affected: str) -> ParsedTag:
    parsed = header_lines(item.data)
    if parsed is None:
        if not item.complete:
            raise ParseError(
                "tag header is incomplete", operation=OPERATION, object_id=item.object_id
            )
        lines, body_start = item.data.rstrip(b"\n").split(b"\n"), len(item.data)
    else:
        lines, body_start = parsed
    target: str | None = None
    target_type: ObjectType | None = None
    for line in lines:
        if line.startswith(b"object ") and target is None:
            value = line[7:]
            if not is_object_id_bytes(value):
                raise ParseError(
                    "tag names an invalid object", operation=OPERATION, object_id=item.object_id
                )
            target = value.decode("ascii")
        elif line.startswith(b"type ") and target_type is None:
            target_type = _TYPES.get(line[5:])
    if target is None or target_type is None:
        raise ParseError("tag header is malformed", operation=OPERATION, object_id=item.object_id)
    size = item.size if item.size is not None else len(item.data)
    message = build_message(item.data[body_start:], size - body_start, cap, affected)
    return ParsedTag(target, target_type, message)


def read_tags(
    context: RepoContext, start: Iterable[tuple[str, str]], runner: GitRunner | None = None
) -> dict[str, ParsedTag]:
    run = runner or context.runner
    cap = context.limits.message_bytes
    names = dict(start)
    tags: dict[str, ParsedTag] = {}
    frontier = list(names)
    depth = 0
    while frontier and depth < MAX_TAG_DEPTH:
        objects = read_objects(
            run,
            frontier,
            context.object_format,
            keep=cap + TAG_HEADER_ROOM,
            operation=OPERATION,
        )
        following: list[str] = []
        for oid, item in objects.items():
            if item.type is not ObjectType.TAG:
                continue
            tag = parse_tag(item, cap, names.get(oid, f"tag object {oid}"))
            tags[oid] = tag
            if tag.target_type is ObjectType.TAG and tag.target not in tags:
                following.append(tag.target)
        frontier = following
        depth += 1
    return tags


@dataclass(frozen=True, slots=True)
class Peeled:
    commit: str | None
    missing: str | None


def peel(target: str, types: dict[str, ObjectInfo], tags: dict[str, ParsedTag]) -> Peeled:
    current = target
    seen: set[str] = set()
    info = types.get(current)
    kind = info.type if info is not None else None
    while kind is ObjectType.TAG:
        if current in seen or current not in tags:
            return Peeled(None, None)
        seen.add(current)
        tag = tags[current]
        current = tag.target
        info = types.get(current)
        if info is not None and not info.present:
            return Peeled(None, current)
        kind = tag.target_type
    if kind is ObjectType.COMMIT:
        info = types.get(current)
        if info is not None and not info.present:
            return Peeled(None, current)
        return Peeled(current, None)
    return Peeled(None, None)


def _tag_chain_ids(tags: dict[str, ParsedTag]) -> list[str]:
    return [tag.target for tag in tags.values()]


def peel_targets(
    context: RepoContext, named: Iterable[tuple[str, str]]
) -> tuple[dict[str, ObjectInfo], dict[str, ParsedTag], dict[str, Peeled]]:
    fmt = context.object_format
    pairs = list(named)
    types = batch_check(context.runner, [oid for oid, _ in pairs], fmt, operation=OPERATION)
    tag_names = [(oid, name) for oid, name in pairs if types[oid].type is ObjectType.TAG]
    tags = read_tags(context, tag_names)
    extra = [oid for oid in _tag_chain_ids(tags) if oid not in types]
    types.update(batch_check(context.runner, extra, fmt, operation=OPERATION))
    peeled = {oid: peel(oid, types, tags) for oid, _ in pairs if types[oid].present}
    return types, tags, peeled


def read_refs(context: RepoContext, snapshot: Snapshot) -> RefsResult:
    named = [(p.target, p.name) for p in snapshot.refs if p.target is not None]
    types, tags, peeled_targets = peel_targets(context, named)
    refs: list[Ref] = []
    gaps: list[Gap] = []
    warnings: list[ReaderWarning] = []
    for position in snapshot.refs:
        target = position.target
        info = types.get(target) if target is not None else None
        target_type = info.type if info is not None else None
        message: Message | None = None
        peeled: str | None = None
        if target is not None and target_type is None:
            gaps.append(missing_object_gap(position.name, target))
            warnings.append(
                ReaderWarning(
                    WarningCode.UNREADABLE_REF_TARGET,
                    f"{position.name} points to an object that is not readable",
                    target,
                )
            )
        elif target is not None:
            result = peeled_targets[target]
            peeled = result.commit
            if result.missing is not None:
                gaps.append(missing_object_gap(position.name, result.missing))
            if target_type is ObjectType.TAG and target in tags:
                message = tags[target].message
                warnings.extend(_message_warnings(position.name, target, message))
        refs.append(
            Ref(
                name=position.name,
                kind=position.kind,
                target=target,
                target_type=target_type,
                peeled_commit=peeled,
                tag_message=message,
                symbolic_target=position.symbolic_target,
                name_raw=position.name_raw,
                symbolic_target_raw=position.symbolic_target_raw,
            )
        )
    return RefsResult(
        head=snapshot.head,
        refs=tuple(refs),
        certainty=with_gaps(COMPLETE, *gaps),
        warnings=tuple(warnings),
    )


def _message_warnings(name: str, oid: str, message: Message) -> list[ReaderWarning]:
    found: list[ReaderWarning] = []
    if message.truncated:
        found.append(ReaderWarning(WarningCode.TRUNCATED, f"message of {name} was truncated", oid))
    if message.altered:
        found.append(
            ReaderWarning(
                WarningCode.TEXT_DECODED_WITH_REPLACEMENT,
                f"message of {name} is not valid UTF-8 and was decoded with replacement",
                oid,
            )
        )
    return found


def reachable_tips(result: RefsResult) -> tuple[str, ...]:
    return tuple(dict.fromkeys(r.peeled_commit for r in result.refs if r.peeled_commit))


def tips_stdin(tips: Iterable[str], fmt: ObjectFormat, exclude: Iterable[str] = ()) -> bytes:
    return revision_lines(tips, fmt, exclude)


def count_reachable(
    context: RepoContext, tips: tuple[str, ...], *, operation: str = "count commits"
) -> int:
    if not tips:
        return 0
    fmt = context.object_format
    count = 0
    with context.runner.stream(
        cmd_rev_list(), operation=operation, stdin=[tips_stdin(tips, fmt)]
    ) as stream:
        for chunk in stream:
            count += chunk.count(b"\n")
        returncode = stream.returncode
        stderr = stream.stderr
    if returncode != 0:
        raise classify_failure(
            context.runner,
            operation=operation,
            returncode=returncode,
            stderr=stderr,
            fmt=fmt,
            needed=tips,
        )
    return count
