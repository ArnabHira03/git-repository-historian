from __future__ import annotations

import re
import time
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Final

from git_repository_historian.models import FilePatch, Hunk, PatchLineKind, decode_text
from git_repository_historian.redaction.detectors import (
    DETECTORS,
    Detector,
    RuleSet,
    Span,
)
from git_repository_historian.redaction.instructions import (
    has_instructions,
    lines_with_instructions,
)
from git_repository_historian.redaction.models import MARKER, Category, Removal, WithholdReason
from git_repository_historian.redaction.passwords import PASSWORD_RULES
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.rules import (
    PrivateKeyRule,
    find_key_lines,
    find_unfinished,
    has_private_key_marker,
    looks_like_key_material,
    may_mention_key,
)
from git_repository_historian.redaction.sensitive_files import (
    FileClass,
    classify_paths,
    find_environment_values,
)

WHOLE_TEXT_RULES: Final[tuple[Detector, ...]] = (PrivateKeyRule(),)
PIECE_RULES: Final[tuple[Detector, ...]] = (*DETECTORS, *PASSWORD_RULES)
SECTION_BYTES: Final = 80
ALLOWABLE: Final = frozenset({Category.TOKEN, Category.PASSWORD, Category.USER_PATTERN})
_TOKEN_BEFORE: Final = re.compile(r"[A-Za-z0-9_\-.+/=]")
_TOKEN_RUN: Final = re.compile(r"[A-Za-z0-9_\-.+/=]*")
_POLICY_REASONS: Final = {
    FileClass.KEY: WithholdReason.KEY_FILE,
    FileClass.CREDENTIAL_CONTAINER: WithholdReason.CREDENTIAL_CONTAINER,
}
_SIDES: Final = (
    frozenset({PatchLineKind.CONTEXT, PatchLineKind.DELETED}),
    frozenset({PatchLineKind.CONTEXT, PatchLineKind.ADDED}),
)


@dataclass(frozen=True, slots=True)
class CleanText:
    text: str
    removals: tuple[Removal, ...] = ()
    altered: bool = False
    withheld: WithholdReason | None = None
    untrusted_instructions: bool = False


@dataclass(frozen=True, slots=True)
class CleanHunk:
    section: CleanText
    lines: tuple[CleanText, ...]
    withheld: WithholdReason | None = None


class _Stopped(Exception):
    def __init__(self, reason: WithholdReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class _FileContext:
    file_class: FileClass = FileClass.ORDINARY
    mentions_key: bool = False
    withheld_hunks: frozenset[int] = frozenset()


def _withheld(reason: WithholdReason, *, altered: bool = False) -> CleanText:
    return CleanText(MARKER, altered=altered, withheld=reason)


def merge_spans(spans: Iterable[Span]) -> list[Span]:
    merged: list[Span] = []
    for span in sorted(spans, key=lambda item: (item.start, -item.end)):
        if span.start >= span.end:
            continue
        if merged and span.start < merged[-1].end:
            last = merged[-1]
            kept = last if last.end - last.start >= span.end - span.start else span
            merged[-1] = Span(last.start, max(last.end, span.end), kept.category, kept.detector)
        else:
            merged.append(span)
    return merged


def _replace(text: str, spans: Sequence[Span]) -> str:
    parts: list[str] = []
    position = 0
    for span in spans:
        parts.extend((text[position : span.start], MARKER))
        position = span.end
    parts.append(text[position:])
    return "".join(parts)


def _removals(spans: Iterable[Span], field: str) -> tuple[Removal, ...]:
    counts = Counter((span.category, span.detector) for span in spans)
    return tuple(
        Removal(category, detector, field, count)
        for (category, detector), count in sorted(counts.items())
    )


class Redactor:
    def __init__(
        self,
        limits: RedactionLimits | None = None,
        *,
        whole_text_rules: Sequence[Detector] = WHOLE_TEXT_RULES,
        piece_rules: Sequence[Detector] = PIECE_RULES,
        allows: Callable[[str], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limits = limits or RedactionLimits()
        self._whole_text_rules = tuple(whole_text_rules)
        self._piece_rules = RuleSet(piece_rules)
        self._allows = allows
        self._clock = clock

    def patch_deadline(self) -> float:
        return self._clock() + self._limits.patch_seconds

    def redact_text(
        self,
        raw: bytes | str,
        field: str,
        *,
        truncated: bool = False,
        deadline: float | None = None,
    ) -> CleanText:
        return self._redact_text(raw, field, _FileContext(), truncated, deadline)

    def redact_file(self, patch: FilePatch, *, deadline: float | None = None) -> list[CleanHunk]:
        try:
            context = self._file_context(patch)
        except Exception:
            return [self._withheld_hunk(hunk, WithholdReason.RULE_FAILED) for hunk in patch.hunks]
        if isinstance(context, WithholdReason):
            return [self._withheld_hunk(hunk, context) for hunk in patch.hunks]
        last = len(patch.hunks) - 1
        return [
            self._withheld_hunk(hunk, WithholdReason.POSSIBLE_KEY_FILE)
            if number in context.withheld_hunks
            else self._redact_hunk(hunk, context, patch.truncated and number == last, deadline)
            for number, hunk in enumerate(patch.hunks)
        ]

    def _file_context(self, patch: FilePatch) -> _FileContext | WithholdReason:
        paths = [path.text for path in (patch.change.old_path, patch.change.new_path) if path]
        file_class = classify_paths(paths)
        if file_class in _POLICY_REASONS:
            return _POLICY_REASONS[file_class]
        if file_class is not FileClass.POSSIBLE_KEY and not any(
            may_mention_key(b"\n".join([line.content for line in hunk.lines]))
            for hunk in patch.hunks
        ):
            return _FileContext(file_class)
        mentions_key = altered = False
        key_hunks: set[int] = set()
        for number, hunk in enumerate(patch.hunks):
            for kinds in _SIDES:
                lines = [decode_text(line.content) for line in hunk.lines if line.kind in kinds]
                side = "\n".join(text for text, _ in lines)
                mentions_key = mentions_key or has_private_key_marker(side)
                altered = altered or any(changed for _, changed in lines)
                if file_class is FileClass.POSSIBLE_KEY and looks_like_key_material(side):
                    key_hunks.add(number)
        if file_class is FileClass.POSSIBLE_KEY and (mentions_key or altered):
            return WithholdReason.POSSIBLE_KEY_FILE
        return _FileContext(file_class, mentions_key, frozenset(key_hunks))

    def _withheld_hunk(self, hunk: Hunk, reason: WithholdReason) -> CleanHunk:
        section = _withheld(reason) if hunk.section else CleanText("")
        return CleanHunk(section, tuple(_withheld(reason) for _ in hunk.lines), reason)

    def _field_deadline(self, deadline: float | None) -> float:
        own = self._clock() + self._limits.field_seconds
        return own if deadline is None else min(own, deadline)

    def _redact_text(
        self,
        raw: bytes | str,
        field: str,
        context: _FileContext,
        truncated: bool,
        deadline: float | None,
    ) -> CleanText:
        if len(raw) > self._limits.field_characters:
            return _withheld(WithholdReason.SIZE_LIMIT)
        text, altered = decode_text(raw) if isinstance(raw, bytes) else (raw, False)
        try:
            limit = self._field_deadline(deadline)
            spans = merge_spans(self._find(text, context, truncated, limit))
            if not spans:
                return CleanText(
                    text, altered=altered, untrusted_instructions=has_instructions(text)
                )
            cleaned = _replace(text, spans)
            if self._finds_secret(cleaned, limit):
                return _withheld(WithholdReason.SECRET_REMAINED, altered=altered)
            return CleanText(
                cleaned,
                _removals(spans, field),
                altered,
                untrusted_instructions=has_instructions(cleaned),
            )
        except _Stopped as stopped:
            return _withheld(stopped.reason, altered=altered)
        except Exception:
            return _withheld(WithholdReason.RULE_FAILED, altered=altered)

    def _redact_hunk(
        self, hunk: Hunk, context: _FileContext, truncated: bool, deadline: float | None
    ) -> CleanHunk:
        section = self._redact_text(
            hunk.section, "section", context, len(hunk.section) >= SECTION_BYTES, deadline
        )
        try:
            lines = self._redact_lines(hunk, context, truncated, self._field_deadline(deadline))
        except _Stopped as stopped:
            return self._withheld_hunk(hunk, stopped.reason)
        except Exception:
            return self._withheld_hunk(hunk, WithholdReason.RULE_FAILED)
        return CleanHunk(section, lines)

    def _redact_lines(
        self, hunk: Hunk, context: _FileContext, truncated: bool, deadline: float
    ) -> tuple[CleanText, ...]:
        size = sum(len(line.content) + 1 for line in hunk.lines)
        if size > self._limits.field_characters:
            raise _Stopped(WithholdReason.SIZE_LIMIT)
        decoded = [decode_text(line.content) for line in hunk.lines]
        texts = [text for text, _ in decoded]
        found: list[list[Span]] = [[] for _ in texts]
        sides = [
            [number for number, line in enumerate(hunk.lines) if line.kind in kinds]
            for kinds in _SIDES
        ]
        last = len(texts) - 1
        for numbers in sides:
            side = [texts[number] for number in numbers]
            cut = truncated and bool(numbers) and numbers[-1] == last
            spans = self._find("\n".join(side), context, cut, deadline)
            for index, span in _split_by_line(side, merge_spans(spans)):
                found[numbers[index]].append(span)
        changed = any(found)
        merged = [merge_spans(spans) if spans else spans for spans in found]
        cleaned = texts
        if changed:
            cleaned = [
                _replace(text, spans) if spans else text
                for text, spans in zip(texts, merged, strict=True)
            ]
            for numbers in sides:
                if self._finds_secret("\n".join(cleaned[n] for n in numbers), deadline):
                    raise _Stopped(WithholdReason.SECRET_REMAINED)
        flagged = {
            numbers[index]
            for numbers in sides
            for index in lines_with_instructions([cleaned[number] for number in numbers])
        }
        self._check_time(deadline)
        return tuple(
            CleanText(
                text,
                _removals(spans, "line") if spans else (),
                altered,
                untrusted_instructions=number in flagged,
            )
            for number, (text, spans, (_, altered)) in enumerate(
                zip(cleaned, merged, decoded, strict=True)
            )
        )

    def _find(
        self, text: str, context: _FileContext, truncated: bool, deadline: float
    ) -> list[Span]:
        spans: list[Span] = []
        if context.file_class is FileClass.ENVIRONMENT:
            values = find_environment_values(text)
            if values is None:
                raise _Stopped(WithholdReason.UNREADABLE_ENVIRONMENT_FILE)
            spans.extend(values)
        if context.mentions_key:
            spans.extend(find_key_lines(text))
        if truncated:
            spans.extend(find_unfinished(text))
        spans.extend(self._detect(text, deadline))
        return spans

    def _finds_secret(self, text: str, deadline: float) -> bool:
        return next(self._detect(text, deadline), None) is not None

    def _detect(self, text: str, deadline: float) -> Iterator[Span]:
        for span in self._detect_all(text, deadline):
            if span.category not in ALLOWABLE or not self._is_allowed(text[span.start : span.end]):
                yield span

    def _is_allowed(self, value: str) -> bool:
        return self._allows is not None and self._allows(value)

    def _detect_all(self, text: str, deadline: float) -> Iterator[Span]:
        for rule in self._whole_text_rules:
            self._check_time(deadline)
            yield from rule.find(text)
        for start, end in self._pieces(text):
            piece = text[start:end]
            self._check_time(deadline)
            for search in self._piece_rules.prepare(piece):
                self._check_time(deadline)
                for span in search():
                    yield _extend_at_edges(text, start, end, span, self._limits.piece_characters)
        self._check_time(deadline)

    def _check_time(self, deadline: float) -> None:
        if self._clock() > deadline:
            raise _Stopped(WithholdReason.TIME_LIMIT)

    def _pieces(self, text: str) -> Iterator[tuple[int, int]]:
        size = self._limits.piece_characters
        overlap = self._limits.overlap_characters
        start = 0
        while start < len(text):
            if len(text) - start <= size:
                yield start, len(text)
                return
            newline = text.rfind("\n", start, start + size)
            if newline >= 0:
                yield start, newline + 1
                start = newline + 1
                continue
            line_end = text.find("\n", start)
            line_end = len(text) if line_end < 0 else line_end + 1
            yield from _windows(start, line_end, size, overlap)
            start = line_end


def _windows(start: int, end: int, size: int, overlap: int) -> Iterator[tuple[int, int]]:
    while end - start > size:
        yield start, start + size
        start += size - overlap
    yield start, end


def _extend_at_edges(text: str, piece_start: int, piece_end: int, span: Span, reach: int) -> Span:
    start, end = piece_start + span.start, piece_start + span.end
    if end == piece_end and end < len(text):
        run = _TOKEN_RUN.match(text, end, end + reach)
        end = end if run is None else run.end()
    if start == piece_start:
        floor = max(0, start - reach)
        while start > floor and _TOKEN_BEFORE.match(text, start - 1) is not None:
            start -= 1
    return Span(start, end, span.category, span.detector)


def _split_by_line(lines: Sequence[str], spans: Iterable[Span]) -> Iterator[tuple[int, Span]]:
    starts: list[int] = []
    position = 0
    for line in lines:
        starts.append(position)
        position += len(line) + 1
    for span in spans:
        index = bisect_right(starts, span.start) - 1
        while index < len(lines) and starts[index] < span.end:
            start = max(span.start - starts[index], 0)
            end = min(span.end - starts[index], len(lines[index]))
            if start < end:
                yield index, Span(start, end, span.category, span.detector)
            index += 1
