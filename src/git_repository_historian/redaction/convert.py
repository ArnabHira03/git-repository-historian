from __future__ import annotations

import re
from collections import Counter, OrderedDict
from collections.abc import Hashable, Iterable, Iterator, Mapping
from dataclasses import replace
from typing import Final, Generic, TypeVar

from git_repository_historian.models import (
    Certainty,
    ChosenCommit,
    Commit,
    CommitText,
    Completeness,
    FileChange,
    FilePatch,
    Gap,
    HeadChange,
    HeadState,
    Hunk,
    Identity,
    LimitRecord,
    Message,
    PatchEntry,
    PatchLine,
    PatchResult,
    Person,
    ReaderWarning,
    Ref,
    RefChange,
    RefChanges,
    RefPosition,
    RefsResult,
    RepoPath,
    Snapshot,
    StreamSummary,
    original_bytes,
)
from git_repository_historian.redaction.engine import CleanHunk, CleanText, Redactor
from git_repository_historian.redaction.fingerprints import Fingerprinter, ref_identifier
from git_repository_historian.redaction.models import (
    MARKER,
    SEAL,
    Category,
    IdentifierType,
    RedactedCertainty,
    RedactedChosenCommit,
    RedactedCommit,
    RedactedCommitText,
    RedactedFileChange,
    RedactedFilePatch,
    RedactedGap,
    RedactedHeadChange,
    RedactedHeadState,
    RedactedHunk,
    RedactedIdentity,
    RedactedLimit,
    RedactedPatchEntry,
    RedactedPatchLine,
    RedactedPatchResult,
    RedactedPerson,
    RedactedRef,
    RedactedRefChange,
    RedactedRefChanges,
    RedactedRefPosition,
    RedactedRefsResult,
    RedactedSnapshot,
    RedactedStreamSummary,
    RedactedText,
    RedactedWarning,
    RedactionGap,
    Removal,
    SafeName,
    WithholdReason,
    contains_marker,
)

CACHED_NAMES: Final = 50_000
CACHED_TEXTS: Final = 10_000
CACHED_LENGTH: Final = 1_024

V = TypeVar("V")


class BoundedCache(Generic[V]):
    def __init__(self, size: int) -> None:
        self._size = size
        self._items: OrderedDict[Hashable, V] = OrderedDict()

    def __len__(self) -> int:
        return len(self._items)

    def get(self, key: Hashable) -> V | None:
        found = self._items.get(key)
        if found is not None:
            self._items.move_to_end(key)
        return found

    def put(self, key: Hashable, value: V) -> None:
        self._items[key] = value
        if len(self._items) > self._size:
            self._items.popitem(last=False)


class Cleaner:
    def __init__(self, redactor: Redactor, fingerprinter: Fingerprinter, version: str) -> None:
        self._redactor = redactor
        self._fingerprinter = fingerprinter
        self._names: BoundedCache[SafeName] = BoundedCache(CACHED_NAMES)
        self._texts: BoundedCache[CleanText] = BoundedCache(CACHED_TEXTS)
        self.identities: BoundedCache[RedactedIdentity] = BoundedCache(CACHED_TEXTS)
        self.version = version

    def message(self, message: Message) -> CleanText:
        return self._redactor.redact_text(message.text, "message", truncated=message.truncated)

    def short(self, text: str, field: str) -> CleanText:
        key = (field, text)
        found = self._texts.get(key)
        if found is None:
            found = self._redactor.redact_text(text, field)
            if len(text) <= CACHED_LENGTH and not _failed(found.withheld):
                self._texts.put(key, found)
        return found

    def name(self, identifier: IdentifierType, text: str, raw: bytes, altered: bool) -> SafeName:
        key = (identifier, raw)
        found = self._names.get(key)
        if found is None:
            found = self._clean_name(identifier, text, raw, altered)
            if len(raw) <= CACHED_LENGTH and not _failed(found.withheld):
                self._names.put(key, found)
        return found

    def fingerprint(self, identifier: IdentifierType, raw: bytes) -> str:
        return self._fingerprinter.fingerprint(identifier, raw)

    def patch_deadline(self) -> float:
        return self._redactor.patch_deadline()

    def file(self, patch: FilePatch, deadline: float) -> list[CleanHunk]:
        return self._redactor.redact_file(patch, deadline=deadline)

    def _clean_name(
        self, identifier: IdentifierType, text: str, raw: bytes, altered: bool
    ) -> SafeName:
        clean = self._redactor.redact_text(text, "name")
        if not clean.removals and clean.withheld is None and not contains_marker(text):
            return SafeName(
                seal=SEAL,
                identifier=identifier,
                text=text,
                fingerprint=self.fingerprint(identifier, raw) if altered else None,
                untrusted_instructions=clean.untrusted_instructions,
                altered=altered,
            )
        return SafeName(
            seal=SEAL,
            identifier=identifier,
            text=MARKER,
            fingerprint=self.fingerprint(identifier, raw),
            removals=clean.removals,
            altered=altered,
            withheld=clean.withheld,
        )


def _failed(reason: WithholdReason | None) -> bool:
    return reason is not None and reason.is_failure


def _relabelled(groups: Iterable[tuple[Removal, ...]], field: str) -> tuple[Removal, ...]:
    counts: Counter[tuple[Category, str]] = Counter()
    for group in groups:
        for removal in group:
            counts[removal.category, removal.detector] += removal.count
    return tuple(
        Removal(category, detector, field, count)
        for (category, detector), count in sorted(counts.items())
    )


class Converter:
    def __init__(self, cleaner: Cleaner, stand_ins: Mapping[str, SafeName] | None = None) -> None:
        self._cleaner = cleaner
        self._stand_ins = dict(stand_ins or {})
        self._replaced = dict(self._stand_ins)
        self._pattern: re.Pattern[str] | None = None
        self._failures: Counter[tuple[WithholdReason, str]] = Counter()

    def snapshot(self, snapshot: Snapshot) -> RedactedSnapshot:
        head = self._head(snapshot.head)
        refs = tuple(self._position(position) for position in snapshot.refs)
        warnings = self._warnings(snapshot.warnings)
        return RedactedSnapshot(
            seal=SEAL,
            policy_version=self._cleaner.version,
            object_format=snapshot.object_format,
            head=head,
            refs=refs,
            shallow_boundary=snapshot.shallow_boundary,
            mailmap_blob=snapshot.mailmap_blob,
            warnings=warnings,
            certainty=self._certainty(snapshot.certainty),
        )

    def refs(self, result: RefsResult) -> RedactedRefsResult:
        head = self._head(result.head)
        names = [self._ref_name(ref.name, ref.name_raw) for ref in result.refs]
        targets = [
            self._optional_ref(ref.symbolic_target, ref.symbolic_target_raw) for ref in result.refs
        ]
        refs = tuple(
            self._ref(ref, name, target)
            for ref, name, target in zip(result.refs, names, targets, strict=True)
        )
        warnings = self._warnings(result.warnings)
        return RedactedRefsResult(
            seal=SEAL,
            policy_version=self._cleaner.version,
            head=head,
            refs=refs,
            warnings=warnings,
            certainty=self._certainty(result.certainty),
        )

    def commit(self, commit: Commit) -> RedactedCommit:
        return RedactedCommit(
            seal=SEAL,
            policy_version=self._cleaner.version,
            sha=commit.sha,
            tree=commit.tree,
            parents=commit.parents,
            author=self._person(commit.author),
            committer=self._person(commit.committer),
            message=self._message(commit.message),
            changes=tuple([self._change(change) for change in commit.changes]),
            changes_base=commit.changes_base,
            changes_unknown=commit.changes_unknown,
            changes_total=commit.changes_total,
            changes_truncation=self._limit(commit.changes_truncation),
            rename_detection=commit.rename_detection,
            missing_parents=commit.missing_parents,
            references=commit.references,
            gaps=self._gaps(commit.gaps),
            warnings=self._warnings(commit.warnings),
        )

    def summary(self, summary: StreamSummary) -> RedactedStreamSummary:
        warnings = self._warnings(summary.warnings)
        return RedactedStreamSummary(
            seal=SEAL,
            policy_version=self._cleaner.version,
            delivered=summary.delivered,
            last_delivered=summary.last_delivered,
            warnings=warnings,
            certainty=self._certainty(summary.certainty),
        )

    def ref_changes(self, result: RefChanges) -> RedactedRefChanges:
        changes = tuple([self._ref_change(change) for change in result.changes])
        head_change = self._head_change(result.head_change)
        warnings = self._warnings(result.warnings)
        return RedactedRefChanges(
            seal=SEAL,
            policy_version=self._cleaner.version,
            changes=changes,
            head_change=head_change,
            newly_reachable=result.newly_reachable,
            newly_unreachable=result.newly_unreachable,
            full_read_required=result.full_read_required,
            mailmap_changed=result.mailmap_changed,
            warnings=warnings,
            certainty=self._certainty(result.certainty),
        )

    def patch(self, result: PatchResult) -> RedactedPatchResult:
        deadline = self._cleaner.patch_deadline()
        files = tuple([self._file(file, deadline) for file in result.files])
        truncation = self._limit(result.truncation)
        warnings = self._warnings(result.warnings)
        return RedactedPatchResult(
            seal=SEAL,
            policy_version=self._cleaner.version,
            commit=result.commit,
            parent=result.parent,
            parent_number=result.parent_number,
            files=files,
            truncation=truncation,
            warnings=warnings,
            certainty=self._certainty(result.certainty),
        )

    def patch_entry(self, entry: PatchEntry) -> RedactedPatchEntry:
        return RedactedPatchEntry(
            seal=SEAL,
            policy_version=self._cleaner.version,
            commit=entry.commit,
            result=None if entry.result is None else self.patch(entry.result),
            skipped=entry.skipped,
        )

    def chosen_commit(self, commit: ChosenCommit) -> RedactedChosenCommit:
        return RedactedChosenCommit(
            seal=SEAL,
            policy_version=self._cleaner.version,
            sha=commit.sha,
            reading=commit.reading,
            text=None if commit.text is None else self._commit_text(commit.text),
            reachability=commit.reachability,
            gap=None if commit.gap is None else self._gap(commit.gap),
        )

    def _commit_text(self, text: CommitText) -> RedactedCommitText:
        return RedactedCommitText(
            seal=SEAL, author=self._person(text.author), message=self._message(text.message)
        )

    def _note(self, reason: WithholdReason | None, field: str) -> None:
        if reason is not None and reason.is_failure:
            self._failures[reason, field] += 1

    def _wrap(self, clean: CleanText, field: str) -> RedactedText:
        self._note(clean.withheld, field)
        return self._text(clean)

    def _text(self, clean: CleanText) -> RedactedText:
        return RedactedText(
            seal=SEAL,
            text=clean.text,
            removals=clean.removals,
            untrusted_instructions=clean.untrusted_instructions,
            altered=clean.altered,
            withheld=clean.withheld,
        )

    def _message(self, message: Message) -> RedactedText:
        clean = self._cleaner.message(message)
        self._note(clean.withheld, "message")
        changed = bool(clean.removals) or clean.withheld is not None
        return RedactedText(
            seal=SEAL,
            text=clean.text,
            removals=clean.removals,
            untrusted_instructions=clean.untrusted_instructions,
            altered=message.altered or clean.altered,
            truncation=self._limit(message.truncation),
            original_size=None if changed else message.original_size,
            withheld=clean.withheld,
        )

    def _label(self, text: str, field: str) -> RedactedText:
        found: list[tuple[Removal, ...]] = []

        def shown(match: re.Match[str]) -> str:
            name = self._replaced[match[0]]
            found.append(name.removals)
            return name.text

        if self._replaced:
            if self._pattern is None:
                longest_first = sorted(self._replaced, key=len, reverse=True)
                self._pattern = re.compile("|".join(map(re.escape, longest_first)))
            text = self._pattern.sub(shown, text)
        clean = self._cleaner.short(text, field)
        if any(found) and clean.withheld is None:
            clean = replace(clean, removals=_relabelled((*found, clean.removals), field))
        return self._wrap(clean, field)

    def _ref_name(self, text: str, raw: bytes | None) -> SafeName:
        name = self._stand_ins.get(text)
        if name is None:
            exact = original_bytes(text, raw)
            name = self._cleaner.name(ref_identifier(exact), text, exact, raw is not None)
            if name.hidden and text not in self._replaced:
                self._replaced[text] = name
                self._pattern = None
        self._note(name.withheld, "name")
        return name

    def _optional_ref(self, text: str | None, raw: bytes | None) -> SafeName | None:
        return None if text is None else self._ref_name(text, raw)

    def _path(self, path: RepoPath | None) -> SafeName | None:
        if path is None:
            return None
        name = self._cleaner.name(IdentifierType.PATH, path.text, path.raw, path.altered)
        self._note(name.withheld, "name")
        return name

    def _head(self, head: HeadState) -> RedactedHeadState:
        return RedactedHeadState(
            seal=SEAL,
            sha=head.sha,
            symbolic_target=self._optional_ref(head.symbolic_target, head.symbolic_target_raw),
            detached=head.detached,
        )

    def _position(self, position: RefPosition) -> RedactedRefPosition:
        return RedactedRefPosition(
            seal=SEAL,
            name=self._ref_name(position.name, position.name_raw),
            kind=position.kind,
            target=position.target,
            symbolic_target=self._optional_ref(
                position.symbolic_target, position.symbolic_target_raw
            ),
        )

    def _ref_change(self, change: RefChange) -> RedactedRefChange:
        return RedactedRefChange(
            seal=SEAL,
            name=self._ref_name(change.name, change.name_raw),
            kind=change.kind,
            change=change.change,
            old_target=change.old_target,
            new_target=change.new_target,
        )

    def _head_change(self, change: HeadChange | None) -> RedactedHeadChange | None:
        if change is None:
            return None
        return RedactedHeadChange(seal=SEAL, old=self._head(change.old), new=self._head(change.new))

    def _ref(self, ref: Ref, name: SafeName, target: SafeName | None) -> RedactedRef:
        return RedactedRef(
            seal=SEAL,
            name=name,
            kind=ref.kind,
            target=ref.target,
            target_type=ref.target_type,
            peeled_commit=ref.peeled_commit,
            tag_message=None if ref.tag_message is None else self._message(ref.tag_message),
            symbolic_target=target,
        )

    def _identity(self, identity: Identity) -> RedactedIdentity:
        found = self._cleaner.identities.get(identity)
        if found is not None:
            return found
        name = self._cleaner.short(identity.name, "person_name")
        email = self._cleaner.short(identity.email, "email")
        found = RedactedIdentity(
            seal=SEAL,
            name=self._wrap(name, "person_name"),
            email=self._wrap(email, "email"),
            altered=identity.altered,
        )
        short = len(identity.name) + len(identity.email) <= CACHED_LENGTH
        if short and not _failed(name.withheld) and not _failed(email.withheld):
            self._cleaner.identities.put(identity, found)
        return found

    def _person(self, person: Person) -> RedactedPerson:
        raw = self._identity(person.raw)
        return RedactedPerson(
            seal=SEAL,
            raw=raw,
            mapped=raw if person.mapped == person.raw else self._identity(person.mapped),
            when=person.when,
        )

    def _change(self, change: FileChange) -> RedactedFileChange:
        return RedactedFileChange(
            seal=SEAL,
            kind=change.kind,
            old_path=self._path(change.old_path),
            new_path=self._path(change.new_path),
            old_mode=change.old_mode,
            new_mode=change.new_mode,
            old_object=change.old_object,
            new_object=change.new_object,
            score=change.score,
            added_lines=change.added_lines,
            deleted_lines=change.deleted_lines,
            line_counts_missing=change.line_counts_missing,
        )

    def _file(self, file: FilePatch, deadline: float) -> RedactedFilePatch:
        cleaned = self._cleaner.file(file, deadline)
        return RedactedFilePatch(
            seal=SEAL,
            change=self._change(file.change),
            binary=file.binary,
            hunks=tuple(
                [self._hunk(hunk, clean) for hunk, clean in zip(file.hunks, cleaned, strict=True)]
            ),
            truncation=self._limit(file.truncation),
            content_missing=file.content_missing,
            too_large=file.too_large,
        )

    def _hunk(self, hunk: Hunk, clean: CleanHunk) -> RedactedHunk:
        self._note(clean.withheld, "hunk")
        if clean.withheld is None:
            self._note(clean.section.withheld, "section")
        return RedactedHunk(
            seal=SEAL,
            old_start=hunk.old_start,
            old_count=hunk.old_count,
            new_start=hunk.new_start,
            new_count=hunk.new_count,
            section=self._text(clean.section),
            lines=tuple(
                [self._line(line, text) for line, text in zip(hunk.lines, clean.lines, strict=True)]
            ),
        )

    def _line(self, line: PatchLine, clean: CleanText) -> RedactedPatchLine:
        return RedactedPatchLine(
            seal=SEAL,
            kind=line.kind,
            content=self._text(clean),
            old_number=line.old_number,
            new_number=line.new_number,
        )

    def _limit(self, limit: LimitRecord | None) -> RedactedLimit | None:
        if limit is None:
            return None
        return RedactedLimit(
            seal=SEAL,
            kind=limit.kind,
            value=limit.value,
            affected=self._label(limit.affected, "affected"),
        )

    def _gaps(self, gaps: Iterable[Gap]) -> tuple[RedactedGap, ...]:
        return tuple([self._gap(gap) for gap in gaps])

    def _gap(self, gap: Gap) -> RedactedGap:
        return RedactedGap(
            seal=SEAL,
            cause=gap.cause,
            affected=self._label(gap.affected, "affected"),
            object_ids=gap.object_ids,
            limit=self._limit(gap.limit),
        )

    def _warnings(self, warnings: Iterable[ReaderWarning]) -> tuple[RedactedWarning, ...]:
        return tuple(
            [
                RedactedWarning(
                    seal=SEAL,
                    code=warning.code,
                    message=self._label(warning.message, "warning"),
                    object_id=warning.object_id,
                )
                for warning in warnings
            ]
        )

    def _certainty(self, certainty: Certainty) -> RedactedCertainty:
        reasons = self._gaps(certainty.reasons)
        failures = tuple(
            RedactionGap(reason, field, count)
            for (reason, field), count in sorted(self._failures.items())
        )
        completeness = certainty.completeness
        if failures and completeness is Completeness.COMPLETE:
            completeness = Completeness.PARTIAL
        return RedactedCertainty(
            seal=SEAL, completeness=completeness, reasons=reasons, redaction_gaps=failures
        )


def _names_in(snapshot: RedactedSnapshot) -> Iterator[SafeName]:
    if snapshot.head.symbolic_target is not None:
        yield snapshot.head.symbolic_target
    for position in snapshot.refs:
        yield position.name
        if position.symbolic_target is not None:
            yield position.symbolic_target


class StandIns:
    def __init__(self, cleaner: Cleaner, *snapshots: RedactedSnapshot) -> None:
        self._cleaner = cleaner
        self._texts: dict[tuple[IdentifierType, str], str] = {}
        self.names: dict[str, SafeName] = {}
        for snapshot in snapshots:
            for name in _names_in(snapshot):
                self._add(name)

    def _add(self, name: SafeName) -> None:
        if name.fingerprint is None:
            return
        key = (name.identifier, name.fingerprint)
        text = self._texts.setdefault(key, f"<hidden name {len(self._texts) + 1}>")
        if text not in self.names or name.hidden:
            self.names[text] = name

    def snapshot(self, snapshot: RedactedSnapshot) -> Snapshot:
        head = snapshot.head
        return Snapshot(
            object_format=snapshot.object_format,
            head=HeadState(head.sha, self._optional(head.symbolic_target), head.detached),
            refs=tuple(
                RefPosition(
                    self._text(position.name),
                    position.kind,
                    position.target,
                    self._optional(position.symbolic_target),
                )
                for position in snapshot.refs
            ),
            shallow_boundary=snapshot.shallow_boundary,
            mailmap_blob=snapshot.mailmap_blob,
        )

    def _optional(self, name: SafeName | None) -> str | None:
        return None if name is None else self._text(name)

    def _text(self, name: SafeName) -> str:
        if not self._texts:
            return name.text
        fingerprint = name.fingerprint or self._cleaner.fingerprint(
            name.identifier, name.text.encode()
        )
        return self._texts.get((name.identifier, fingerprint), name.text)
