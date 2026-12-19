from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from hashlib import blake2b
from pathlib import Path
from secrets import token_bytes
from typing import Any

from git_repository_historian.models import Commit, FilePatch, Message, PatchLineKind, decode_text
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.engine import CleanText, Redactor
from git_repository_historian.redaction.models import MARKER, Category
from tests.redaction.evaluation.entropy import entropy_spans
from tests.redaction.evaluation.planted import Part

REPOSITORIES = {
    Part.DEVELOPMENT: {
        "requests": "76dfda3dbbe33933fa68700320ad889a3b97aa6a",
        "gin": "fb80bbdcf8d22f4e2fdc49adaae49ea2b58509f7",
        "ripgrep": "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f",
        "awesome-compose": "2fee7d3e736cd8a6576bdbc8ac8b85508b5f5959",
    },
    Part.FINAL: {
        "gson": "e44a74aa314719656369f5f6773fe0d358f8a8cd",
        "express": "43fca52d28a422c8be48fd489cbd4f2d6152bab6",
    },
}
CONTEXT = 110
_SHAPES = ((re.compile("[a-z]"), "a"), (re.compile("[A-Z]"), "A"), (re.compile("[0-9]"), "9"))
_WORDLIKE = re.compile(r"[A-Za-z]+(?:[ _\-.][A-Za-z]+)*")
_ORDINARY = frozenset(
    {"foobar", "mysecret", "mypassword", "postgres", "mysql", "password", "secret", "token"}
)


@dataclass(slots=True)
class Finding:
    detector: str
    shape: str
    ordinary_word: bool
    context: str
    repository: str
    commit: str
    place: str
    count: int = 1


@dataclass(slots=True)
class HistoryReport:
    repository: str
    commits: int = 0
    patches: int = 0
    files: int = 0
    fields: Counter[str] = field(default_factory=Counter)
    withheld: Counter[str] = field(default_factory=Counter)
    removed: Counter[str] = field(default_factory=Counter)
    lines_changed: Counter[str] = field(default_factory=Counter)
    instructions: Counter[str] = field(default_factory=Counter)
    flagged: list[str] = field(default_factory=list)
    entropy_lines: Counter[str] = field(default_factory=Counter)
    findings: dict[str, Finding] = field(default_factory=dict)
    entropy_findings: dict[str, Finding] = field(default_factory=dict)
    slowest_patch: float = 0.0
    incomplete: Counter[str] = field(default_factory=Counter)

    def as_dict(self) -> dict[str, Any]:
        found = {item.name: getattr(self, item.name) for item in fields(self)}
        for name in ("findings", "entropy_findings"):
            ordered = sorted(found[name].values(), key=lambda item: -item.count)
            found[name] = [asdict(item) for item in ordered]
        return found


def shape(value: str) -> str:
    for pattern, letter in _SHAPES:
        value = pattern.sub(letter, value)
    return value if len(value) <= 60 else f"{value[:40]}... ({len(value)})"


def removed_values(raw: str, cleaned: str) -> Iterator[tuple[str, str]]:
    pieces = cleaned.split(MARKER)
    pattern = "(.*?)".join(map(re.escape, pieces))
    match = re.fullmatch(pattern, raw, re.DOTALL)
    for number, value in enumerate(match.groups() if match is not None else (raw,)):
        before = pieces[number][-CONTEXT:]
        after = pieces[number + 1][:CONTEXT] if number + 1 < len(pieces) else ""
        yield value, f"{before}{MARKER}{after}"


class HistoryMeasurement:
    def __init__(self, folder: Path, repository: str) -> None:
        self._reader = LocalGitReader(folder / f"{repository}.git")
        self._redactor = Redactor()
        self._salt = token_bytes(16)
        self.report = HistoryReport(repository)

    def run(self) -> HistoryReport:
        snapshot = self._reader.snapshot()
        commits: list[str] = []
        with self._reader.commits(snapshot) as stream:
            for commit in stream:
                self._commit(commit)
                commits.append(commit.sha)
        for sha in commits:
            result = self._reader.patch(snapshot, sha)
            self.report.incomplete[result.certainty.completeness] += 1
            started = time.perf_counter()
            for file in result.files:
                self._file(sha, file)
            self.report.slowest_patch = max(
                self.report.slowest_patch, time.perf_counter() - started
            )
            self.report.patches += 1
        return self.report

    def _commit(self, commit: Commit) -> None:
        self.report.commits += 1
        self._message(commit.sha, commit.message)
        for person in (commit.author, commit.committer):
            for identity in (person.raw, person.mapped):
                self._text(commit.sha, "identity", identity.name)
                self._text(commit.sha, "identity", identity.email)
        for change in commit.changes:
            for path in (change.old_path, change.new_path):
                if path is not None:
                    self._text(commit.sha, "path", path.text)

    def _message(self, sha: str, message: Message) -> None:
        clean = self._redactor.redact_text(message.text, "message", truncated=message.truncated)
        self._record(sha, "message", "message", message.text, clean)

    def _text(self, sha: str, kind: str, text: str) -> None:
        self._record(sha, kind, kind, text, self._redactor.redact_text(text, kind))

    def _file(self, sha: str, file: FilePatch) -> None:
        self.report.files += 1
        change = file.change
        path = change.new_path or change.old_path
        name = "" if path is None else path.text
        for raw, clean in zip(file.hunks, self._redactor.redact_file(file), strict=True):
            self._record(sha, "section", name, decode_text(raw.section)[0], clean.section)
            for line, cleaned in zip(raw.lines, clean.lines, strict=True):
                number = line.new_number or line.old_number
                sign = "-" if line.kind is PatchLineKind.DELETED else "+"
                place = f"{name}:{sign}{number}"
                self._record(sha, "line", place, decode_text(line.content)[0], cleaned)

    def _record(self, sha: str, kind: str, place: str, raw: str, clean: CleanText) -> None:
        if not raw:
            return
        report = self.report
        report.fields[kind] += 1
        if clean.untrusted_instructions:
            report.instructions[kind] += 1
            if len(report.flagged) < 100:
                report.flagged.append(f"{sha[:12]} {place}")
        if clean.withheld is not None:
            report.withheld[f"{kind}: {clean.withheld}"] += 1
            return
        if clean.removals:
            report.lines_changed[kind] += 1
            for removal in clean.removals:
                report.removed[removal.detector] += removal.count
            names = "+".join(removal.detector for removal in clean.removals)
            for value, context in removed_values(raw, clean.text):
                self._add(report.findings, names, value, context, sha, place)
        if kind in ("line", "message"):
            spans = list(entropy_spans(clean.text))
            for span in spans:
                value = clean.text[span.start : span.end]
                context = (
                    clean.text[max(0, span.start - CONTEXT) : span.start]
                    + "[ENTROPY]"
                    + clean.text[span.end : span.end + CONTEXT]
                )
                self._add(report.entropy_findings, span.detector, value, context, sha, place)
            for name in {span.detector for span in spans}:
                report.entropy_lines[name] += 1

    def _add(
        self, found: dict[str, Finding], names: str, value: str, context: str, sha: str, place: str
    ) -> None:
        multi_line = names == Category.PRIVATE_KEY
        group = place.rsplit(":", 1)[0] if multi_line else value
        key = blake2b(f"{names}\0{group}".encode(), key=self._salt).hexdigest()
        known = found.get(key)
        if known is not None:
            known.count += 1
            return
        bare = value.strip().lower()
        found[key] = Finding(
            names,
            shape(value),
            bare in _ORDINARY or _WORDLIKE.fullmatch(bare) is not None,
            context.strip(),
            self.report.repository,
            sha[:12],
            place,
        )


def measure_repository(folder: Path, repository: str) -> dict[str, Any]:
    return HistoryMeasurement(folder, repository).run().as_dict()


def check_pinned(folder: Path, part: Part) -> None:
    for name, expected in REPOSITORIES[part].items():
        head = LocalGitReader(folder / f"{name}.git").snapshot().head.sha
        if head != expected:
            raise SystemExit(f"{name} is at {head}, expected {expected}")
