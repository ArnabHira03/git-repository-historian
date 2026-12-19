from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final, TypeVar

from git_repository_historian.models import ChangeKind, GapCause, PatchLineKind, PatchSkip
from git_repository_historian.redaction.convert import BoundedCache
from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.redaction.models import (
    RedactedCertainty,
    RedactedCommit,
    RedactedFileChange,
    RedactedFilePatch,
    RedactedIdentity,
    RedactedPatchEntry,
    RedactedPerson,
    RedactedRefsResult,
    RedactedSnapshot,
    RedactedStreamSummary,
    SafeName,
)
from git_repository_historian.redaction.restore import restore, save
from git_repository_historian.store.models import CodeStatus, StoredCommit, Visibility

CACHED_ROWS: Final = 50_000
_EXTRA: Final = {
    field.name: field.default
    for field in dataclasses.fields(RedactedCommit)
    if field.name
    in {
        "changes_base",
        "changes_unknown",
        "changes_total",
        "changes_truncation",
        "rename_detection",
        "missing_parents",
        "gaps",
        "warnings",
    }
}
_CHANGE_FIELDS: Final = (
    "kind",
    "old_path",
    "new_path",
    "old_mode",
    "new_mode",
    "old_object",
    "new_object",
    "score",
    "added_lines",
    "deleted_lines",
    "line_counts_missing",
)
_OBJECTS: Final = ("old_object", "new_object")
_MISSING: Final = frozenset(
    {GapCause.MISSING_OBJECT, GapCause.DAMAGED_OBJECT, GapCause.SHALLOW_BOUNDARY}
)

T = TypeVar("T")


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def parse(text: Any) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError, RecursionError):
        pass
    raise RestoreError


def _fields(text: Any) -> dict[str, Any]:
    found = parse(text) if text != "" else {}
    if type(found) is not dict:
        raise RestoreError
    return found


def saved_fields(value: Any) -> dict[str, Any]:
    found = save(value)
    assert isinstance(found, dict)
    return found


def to_blob(object_id: str) -> bytes:
    return bytes.fromhex(object_id)


def from_blob(value: Any) -> str:
    if type(value) is not bytes:
        raise RestoreError
    return value.hex()


def member(kind: type[T], value: Any) -> T:
    try:
        return kind(value)  # type: ignore[call-arg]
    except ValueError:
        pass
    raise RestoreError


def known_level(commit: RedactedCommit) -> int:
    if commit.changes_unknown:
        return 0
    failed = any(
        text.withheld is not None and text.withheld.is_failure
        for person in (commit.author, commit.committer)
        for text in (commit.message, person.raw.name, person.raw.email)
    )
    cut = commit.changes_truncation is not None or commit.message.truncation is not None
    return 1 if commit.gaps or cut or failed else 2


@dataclass(frozen=True, slots=True)
class _Row:
    id: int
    known: int
    visibility: str
    redacted_again: int
    details: str
    message: str


class Records:
    def __init__(self, connection: sqlite3.Connection, policy_version: str) -> None:
        self._connection = connection
        self._version = policy_version
        self._people: BoundedCache[int] = BoundedCache(CACHED_ROWS)
        self._paths: BoundedCache[int] = BoundedCache(CACHED_ROWS)

    def forget_cached_rows(self) -> None:
        self._people = BoundedCache(CACHED_ROWS)
        self._paths = BoundedCache(CACHED_ROWS)

    def _person_id(self, identity: RedactedIdentity) -> int:
        key = (identity.name, identity.email, identity.altered)
        found = self._people.get(key)
        if found is None:
            details = saved_fields(identity)
            name, email = details["name"].pop("text"), details["email"].pop("text")
            details = {key: value for key, value in details.items() if value}
            row = (name, email, dump(details) if details else "")
            found, _ = self._intern("people", ("name", "email", "details"), row)
            self._people.put(key, found)
        return found

    def _path_id(self, path: SafeName | None) -> int | None:
        if path is None:
            return None
        found = self._paths.get(path)
        if found is None:
            details = saved_fields(path)
            text, fingerprint = details.pop("text"), details.pop("fingerprint", "")
            del details["identifier"]
            row = (text, fingerprint, dump(details) if details else "")
            found, added = self._intern("paths", ("text", "fingerprint", "details"), row)
            if added and not path.hidden:
                self._connection.execute(
                    "INSERT INTO path_search (rowid, text) VALUES (?, ?)", (found, text)
                )
            self._paths.put(path, found)
        return found

    def _intern(
        self, table: str, columns: tuple[str, str, str], row: tuple[str, str, str]
    ) -> tuple[int, bool]:
        where = " AND ".join(f"{column} = ?" for column in columns)
        found = self._connection.execute(
            f"SELECT id FROM {table} WHERE {where}",  # noqa: S608
            row,
        ).fetchone()
        if found is not None:
            return int(found[0]), False
        cursor = self._connection.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES (?, ?, ?)",  # noqa: S608
            row,
        )
        assert cursor.lastrowid is not None
        return cursor.lastrowid, True

    def _find(self, sha: str) -> _Row | None:
        row = self._connection.execute(
            "SELECT id, known, visibility, redacted_again, details, message "
            "FROM commits WHERE sha = ?",
            (to_blob(sha),),
        ).fetchone()
        return None if row is None else _Row(*row)

    def put(
        self, commit: RedactedCommit, visibility: Visibility, *, redacted_again: bool = False
    ) -> tuple[int, bool]:
        text = saved_fields(commit.message)
        message: str = text.pop("text")
        details: dict[str, Any] = {"message": text}
        for name, default in _EXTRA.items():
            value = getattr(commit, name)
            if value != default:
                details[name] = save(value)
        content = dump(details)
        known = known_level(commit)
        people = self._people_columns(commit)
        row = self._find(commit.sha)
        if row is None:
            status = CodeStatus.MERGE if len(commit.parents) > 1 else CodeStatus.WAITING
            cursor = self._connection.execute(
                "INSERT INTO commits (sha, tree, author, author_mapped, author_seconds, "
                "author_offset, committer, committer_mapped, committer_seconds, "
                "committer_offset, message, details, known, visibility, redacted_again, "
                "code_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_blob(commit.sha),
                    None if commit.tree is None else to_blob(commit.tree),
                    *people,
                    message,
                    content,
                    known,
                    visibility.value,
                    int(redacted_again),
                    status.value,
                ),
            )
            assert cursor.lastrowid is not None
            self._write_parts(cursor.lastrowid, commit)
            self._connection.execute(
                "INSERT INTO message_search (rowid, message) VALUES (?, ?)",
                (cursor.lastrowid, message),
            )
            return cursor.lastrowid, True
        self._connection.execute(
            "UPDATE commits SET author = ?, author_mapped = ?, author_seconds = ?, "
            "author_offset = ?, committer = ?, committer_mapped = ?, committer_seconds = ?, "
            "committer_offset = ?, visibility = ? WHERE id = ?",
            (*people, visibility.value, row.id),
        )
        returned = bool(row.redacted_again) or row.visibility == Visibility.GONE
        if returned or (known >= row.known and (row.details, row.message) != (content, message)):
            self._replace(row, commit, message, content, known)
        if returned:
            self.drop_code(row.id)
            self._connection.execute(
                "UPDATE commits SET redacted_again = 0, code_certainty = NULL, code_status = ? "
                "WHERE id = ? AND code_status <> ?",
                (CodeStatus.WAITING.value, row.id, CodeStatus.MERGE.value),
            )
            self._connection.execute(
                "UPDATE commits SET redacted_again = 0 WHERE id = ?", (row.id,)
            )
        return row.id, False

    @staticmethod
    def _moment(person: RedactedPerson) -> tuple[int, int]:
        saved = save(person.when)
        assert isinstance(saved, list)
        return saved[0], saved[1]

    def _people_columns(self, commit: RedactedCommit) -> tuple[int, ...]:
        found: list[int] = []
        for person in (commit.author, commit.committer):
            found += [self._person_id(person.raw), self._person_id(person.mapped)]
            found += self._moment(person)
        return tuple(found)

    def _replace(
        self, row: _Row, commit: RedactedCommit, message: str, content: str, known: int
    ) -> None:
        for table in ("parents", "changes", "commit_references"):
            self._connection.execute(
                f"DELETE FROM {table} WHERE commit_id = ?",  # noqa: S608
                (row.id,),
            )
        if row.message != message:
            self._connection.execute(
                "INSERT INTO message_search (message_search, rowid, message) "
                "VALUES ('delete', ?, ?)",
                (row.id, row.message),
            )
            self._connection.execute(
                "INSERT INTO message_search (rowid, message) VALUES (?, ?)", (row.id, message)
            )
        self._connection.execute(
            "UPDATE commits SET tree = ?, message = ?, details = ?, known = ? WHERE id = ?",
            (
                None if commit.tree is None else to_blob(commit.tree),
                message,
                content,
                known,
                row.id,
            ),
        )
        self._write_parts(row.id, commit)

    def _write_parts(self, row: int, commit: RedactedCommit) -> None:
        self._connection.executemany(
            "INSERT INTO parents VALUES (?, ?, ?)",
            [(row, number, to_blob(parent)) for number, parent in enumerate(commit.parents)],
        )
        self._connection.executemany(
            "INSERT INTO changes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [self._change_row(row, number, item) for number, item in enumerate(commit.changes)],
        )
        self._connection.executemany(
            "INSERT INTO commit_references VALUES (?, ?, ?, ?, ?)",
            [
                (row, number, item.kind.value, to_blob(item.object_id), item.available)
                for number, item in enumerate(commit.references)
            ],
        )

    def _change_row(self, row: int, number: int, change: RedactedFileChange) -> tuple[Any, ...]:
        missing = change.line_counts_missing
        return (
            row,
            number,
            change.kind.value,
            self._path_id(change.old_path),
            self._path_id(change.new_path),
            change.old_mode,
            change.new_mode,
            None if change.old_object is None else to_blob(change.old_object),
            None if change.new_object is None else to_blob(change.new_object),
            change.score,
            change.added_lines,
            change.deleted_lines,
            None if missing is None else missing.value,
        )

    def drop_code(self, row: int) -> None:
        files = self._connection.execute(
            "SELECT id FROM code_files WHERE commit_id = ?", (row,)
        ).fetchall()
        self._connection.executemany("DELETE FROM code_search WHERE rowid = ?", files)
        self._connection.execute("DELETE FROM code_files WHERE commit_id = ?", (row,))

    def put_code(self, row: int, entry: RedactedPatchEntry) -> CodeStatus:
        self.drop_code(row)
        certainty: RedactedCertainty | None = None
        visibility: Visibility | None = None
        if entry.result is None:
            merged = entry.skipped is PatchSkip.MERGE
            status = CodeStatus.MERGE if merged else CodeStatus.CONTENT_MISSING
        else:
            certainty = entry.result.certainty
            withheld = False
            for file in entry.result.files:
                withheld = self._put_file(row, file) or withheld
            causes = {gap.cause for gap in certainty.reasons}
            absent = any(
                gap.cause is GapCause.MISSING_OBJECT and entry.commit in gap.object_ids
                for gap in certainty.reasons
            )
            visibility = Visibility.GONE if absent else None
            if causes & _MISSING:
                status = CodeStatus.CONTENT_MISSING
            elif causes:
                status = CodeStatus.LIMIT_REACHED
            elif withheld or certainty.redaction_gaps:
                status = CodeStatus.WITHHELD
            else:
                status = CodeStatus.INDEXED
        complete = certainty is None or status is CodeStatus.INDEXED
        self._connection.execute(
            "UPDATE commits SET code_status = ?, code_certainty = ?, "
            "visibility = coalesce(?, visibility) WHERE id = ?",
            (
                status.value,
                None if complete else dump(save(certainty)),
                None if visibility is None else visibility.value,
                row,
            ),
        )
        return status

    def _put_file(self, row: int, file: RedactedFilePatch) -> bool:
        added: list[str] = []
        deleted: list[str] = []
        withheld = False
        for hunk in file.hunks:
            for line in hunk.lines:
                if line.content.withheld is not None:
                    withheld = True
                elif line.kind is PatchLineKind.ADDED:
                    added.append(line.content.text)
                elif line.kind is PatchLineKind.DELETED:
                    deleted.append(line.content.text)
        if added or deleted:
            change = file.change
            cursor = self._connection.execute(
                "INSERT INTO code_files (commit_id, old_path, new_path) VALUES (?, ?, ?)",
                (row, self._path_id(change.old_path), self._path_id(change.new_path)),
            )
            self._connection.execute(
                "INSERT INTO code_search (rowid, added, deleted) VALUES (?, ?, ?)",
                (cursor.lastrowid, "\n".join(added), "\n".join(deleted)),
            )
        return withheld

    def put_snapshot(
        self,
        snapshot: RedactedSnapshot,
        summary: RedactedStreamSummary,
        refs: RedactedRefsResult,
        taken: int,
    ) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO snapshot VALUES (1, ?, ?, ?, ?)",
            (
                dump(save(snapshot)),
                dump(save(summary.certainty)),
                dump(save((*snapshot.warnings, *summary.warnings))),
                taken,
            ),
        )
        self._connection.execute("DELETE FROM refs")
        self._connection.executemany(
            "INSERT INTO refs VALUES (?, ?)",
            [(number, dump(save(ref))) for number, ref in enumerate(refs.refs)],
        )

    def snapshot(self) -> RedactedSnapshot:
        row = self._connection.execute("SELECT saved FROM snapshot").fetchone()
        if row is None:
            raise RestoreError
        return restore(RedactedSnapshot, parse(row[0]))

    def history(self) -> RedactedCertainty:
        row = self._connection.execute("SELECT certainty FROM snapshot").fetchone()
        if row is None:
            raise RestoreError
        return restore(RedactedCertainty, parse(row[0]))

    def path(self, row: int | None) -> SafeName | None:
        if row is None:
            return None
        found = self._connection.execute(
            "SELECT text, fingerprint, details FROM paths WHERE id = ?", (row,)
        ).fetchone()
        if found is None:
            raise RestoreError
        return restore(SafeName, _path_fields(*found))

    def _identity_fields(self, row: int) -> dict[str, Any]:
        found = self._connection.execute(
            "SELECT name, email, details FROM people WHERE id = ?", (row,)
        ).fetchone()
        if found is None:
            raise RestoreError
        details = _fields(found[2])
        for name, text in (("name", found[0]), ("email", found[1])):
            part = details.setdefault(name, {})
            if type(part) is not dict:
                raise RestoreError
            part["text"] = text
        return details

    def load(self, ids: Iterable[int]) -> list[StoredCommit]:
        return [self._load(row) for row in ids]

    def _load(self, row: int) -> StoredCommit:
        found = self._connection.execute(
            "SELECT sha, tree, author, author_mapped, author_seconds, author_offset, committer, "
            "committer_mapped, committer_seconds, committer_offset, message, details, visibility, "
            "redacted_again, code_status, code_certainty FROM commits WHERE id = ?",
            (row,),
        ).fetchone()
        if found is None:
            raise RestoreError
        details = _fields(found[11])
        message = details.pop("message", None)
        if type(message) is not dict or not details.keys() <= _EXTRA.keys():
            raise RestoreError
        fields = {
            "policy_version": self._version,
            "sha": from_blob(found[0]),
            "tree": None if found[1] is None else from_blob(found[1]),
            "parents": self.parents(row),
            "author": self._person_fields(*found[2:6]),
            "committer": self._person_fields(*found[6:10]),
            "message": message | {"text": found[10]},
            "changes": self._changes(row),
            "references": self._references(row),
            **details,
        }
        return StoredCommit(
            restore(RedactedCommit, fields),
            member(Visibility, found[12]),
            member(CodeStatus, found[14]),
            None if found[15] is None else restore(RedactedCertainty, parse(found[15])),
            bool(found[13]),
        )

    def _person_fields(self, raw: int, mapped: int, seconds: int, offset: int) -> dict[str, Any]:
        return {
            "raw": self._identity_fields(raw),
            "mapped": self._identity_fields(mapped),
            "when": [seconds, offset],
        }

    def parents(self, row: int) -> list[str]:
        return [
            from_blob(parent)
            for (parent,) in self._connection.execute(
                "SELECT parent FROM parents WHERE commit_id = ? ORDER BY position", (row,)
            )
        ]

    def _references(self, row: int) -> list[dict[str, Any]]:
        return [
            {
                "kind": kind,
                "object_id": from_blob(object_id),
                "available": None if available is None else bool(available),
            }
            for kind, object_id, available in self._connection.execute(
                "SELECT kind, object_id, available FROM commit_references "
                "WHERE commit_id = ? ORDER BY position",
                (row,),
            )
        ]

    def _changes(self, row: int) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            f"SELECT {', '.join(f'c.{name}' for name in _CHANGE_FIELDS)}, "  # noqa: S608
            "o.text, o.fingerprint, o.details, n.text, n.fingerprint, n.details "
            "FROM changes c LEFT JOIN paths o ON o.id = c.old_path "
            "LEFT JOIN paths n ON n.id = c.new_path WHERE c.commit_id = ? ORDER BY c.position",
            (row,),
        )
        changes: list[dict[str, Any]] = []
        for found in rows:
            fields = dict(zip(_CHANGE_FIELDS, found, strict=False))
            for name in _OBJECTS:
                if fields[name] is not None:
                    fields[name] = from_blob(fields[name])
            for name, path in (("old_path", found[11:14]), ("new_path", found[14:17])):
                if fields[name] is not None:
                    fields[name] = _path_fields(*path)
            changes.append(fields)
        return changes

    def ids(self, shas: Sequence[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for sha in shas:
            row = self._connection.execute(
                "SELECT id FROM commits WHERE sha = ?", (to_blob(sha),)
            ).fetchone()
            if row is not None:
                found[sha] = row[0]
        return found


def _path_fields(text: Any, fingerprint: Any, details: Any) -> dict[str, Any]:
    fields = _fields(details) | {"identifier": "path", "text": text}
    if fingerprint != "":
        fields["fingerprint"] = fingerprint
    return fields


def change_kind(value: Any) -> ChangeKind:
    return member(ChangeKind, value)
