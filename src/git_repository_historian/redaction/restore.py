from __future__ import annotations

import dataclasses
import re
import types
from collections.abc import Callable, Mapping
from dataclasses import MISSING, dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, Final, TypeVar, Union, get_args, get_origin, get_type_hints

from git_repository_historian.models import CommitReference, LimitKind, LimitRecord, Message
from git_repository_historian.redaction.convert import Cleaner
from git_repository_historian.redaction.engine import CleanText
from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.redaction.models import (
    MARKER,
    SEAL,
    LocalRecord,
    RedactedCommit,
    RedactedFileChange,
    RedactedIdentity,
    RedactedLimit,
    RedactedPerson,
    RedactedText,
    RedactedWarning,
    RedactionGap,
    Removal,
    SafeName,
)

Saved = None | bool | int | float | str | list[Any] | dict[str, Any]
Check = Callable[[Any], Any]
T = TypeVar("T")

_OBJECT_ID: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MAILMAP: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})(?::\.mailmap)?")
_MODE: Final = re.compile(r"[0-7]{6}")
_FINGERPRINT: Final = re.compile(r"[0-9a-f]{64}")
_VERSION: Final = re.compile(r"(?:local|external)-[0-9a-f]{32}")
_LABEL: Final = re.compile(r"[A-Za-z0-9_:-]{1,80}")

_OBJECT_ID_FIELDS: Final = (
    "sha",
    "tree",
    "commit",
    "parent",
    "target",
    "peeled_commit",
    "object_id",
    "old_object",
    "new_object",
    "old_target",
    "new_target",
    "last_delivered",
    "parents",
    "missing_parents",
    "object_ids",
    "shallow_boundary",
    "newly_reachable",
    "newly_unreachable",
)
_FORMS: Final[Mapping[str, re.Pattern[str] | None]] = {
    **dict.fromkeys(_OBJECT_ID_FIELDS, _OBJECT_ID),
    "mailmap_blob": _MAILMAP,
    "old_mode": _MODE,
    "new_mode": _MODE,
    "fingerprint": _FINGERPRINT,
    "policy_version": _VERSION,
    "detector": _LABEL,
    "field": _LABEL,
    "text": None,
}


def _refuse() -> RestoreError:
    return RestoreError()


def _exact(kind: type) -> Check:
    def check(value: Any) -> Any:
        if type(value) is not kind:
            raise _refuse()
        return value

    return check


def _text(form: re.Pattern[str] | None) -> Check:
    def check(value: Any) -> Any:
        if type(value) is not str or (form is not None and form.fullmatch(value) is None):
            raise _refuse()
        return value

    return check


def _member(kind: type[StrEnum]) -> Check:
    members = {member.value: member for member in kind}

    def check(value: Any) -> Any:
        found = members.get(value) if type(value) is str else None
        if found is None:
            raise _refuse()
        return found

    return check


def _moment(value: Any) -> datetime:
    if type(value) is not list or len(value) != 2 or any(type(part) is not int for part in value):
        raise _refuse()
    seconds, offset = value
    try:
        return datetime.fromtimestamp(seconds, timezone(timedelta(seconds=offset)))
    except (OverflowError, OSError, ValueError):
        pass
    raise _refuse()


def _items(check: Check) -> Check:
    def checked(value: Any) -> Any:
        if type(value) is not list:
            raise _refuse()
        return tuple([check(item) for item in value])

    return checked


def _either(checks: list[Check], optional: bool) -> Check:
    def checked(value: Any) -> Any:
        if value is None and optional:
            return None
        for check in checks:
            try:
                return check(value)
            except RestoreError:
                continue
        raise _refuse()

    return checked


def _checker(name: str, hint: Any) -> Check:
    origin = get_origin(hint)
    if origin in (Union, types.UnionType):
        parts = [part for part in get_args(hint) if part is not types.NoneType]
        optional = len(parts) < len(get_args(hint))
        if len(parts) == 1:
            check = _checker(name, parts[0])
            return lambda value: None if value is None and optional else check(value)
        return _either([_checker(name, part) for part in parts], optional)
    if origin is tuple:
        return _items(_checker(name, get_args(hint)[0]))
    if hint is str:
        return _text(_FORMS[name])
    if hint in (bool, int, float):
        return _exact(hint)
    if hint is datetime:
        return _moment
    if issubclass(hint, StrEnum):
        return _member(hint)
    return lambda value: restore(hint, value)


@dataclass(frozen=True, slots=True)
class _Plan:
    checks: Mapping[str, Check]
    required: frozenset[str]
    defaults: Mapping[str, Any]
    sealed: bool


_PLANS: Final[dict[type, _Plan]] = {}


def _plan(kind: type) -> _Plan:
    found = _PLANS.get(kind)
    if found is None:
        hints = get_type_hints(kind)
        fields = dataclasses.fields(kind)
        found = _Plan(
            {field.name: _checker(field.name, hints[field.name]) for field in fields},
            frozenset(field.name for field in fields if field.default is MISSING),
            {field.name: field.default for field in fields if field.default is not MISSING},
            issubclass(kind, LocalRecord),
        )
        _PLANS[kind] = found
    return found


def restore(kind: type[T], saved: object) -> T:
    plan = _plan(kind)
    if type(saved) is not dict or not plan.required <= saved.keys() <= plan.checks.keys():
        raise _refuse()
    values = {name: plan.checks[name](value) for name, value in saved.items()}
    if plan.sealed:
        values["seal"] = SEAL
    try:
        return kind(**values)
    except (TypeError, ValueError):
        pass
    raise _refuse()


def save(value: Any) -> Saved:
    if value is None or type(value) in (str, int, bool, float):
        return value  # type: ignore[no-any-return]
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple):
        return [save(item) for item in value]
    if isinstance(value, datetime):
        offset = value.utcoffset()
        assert offset is not None
        return [int(value.timestamp()), int(offset.total_seconds())]
    if not isinstance(value, (LocalRecord, Removal, RedactionGap, CommitReference)):
        raise TypeError("only redacted values can be saved")
    plan = _plan(type(value))
    found: dict[str, Any] = {}
    for name in plan.checks:
        item = getattr(value, name)
        if name not in plan.defaults or item != plan.defaults[name]:
            found[name] = save(item)
    return found


def _joined(first: tuple[Removal, ...], second: tuple[Removal, ...]) -> tuple[Removal, ...]:
    counts: dict[tuple[Any, str, str], int] = {}
    for removal in (*first, *second):
        key = (removal.category, removal.detector, removal.field)
        counts[key] = counts.get(key, 0) + removal.count
    return tuple(Removal(*key, count) for key, count in counts.items())


class Renewer:
    def __init__(self, cleaner: Cleaner) -> None:
        self._cleaner = cleaner

    def commit(self, commit: RedactedCommit) -> RedactedCommit:
        return replace(
            commit,
            seal=SEAL,
            policy_version=self._cleaner.version,
            author=self._person(commit.author),
            committer=self._person(commit.committer),
            message=self._message(commit.message),
            changes=tuple([self._change(change) for change in commit.changes]),
            changes_truncation=self._limit(commit.changes_truncation),
            gaps=tuple(
                [
                    replace(
                        gap,
                        seal=SEAL,
                        affected=self._short(gap.affected, "affected"),
                        limit=self._limit(gap.limit),
                    )
                    for gap in commit.gaps
                ]
            ),
            warnings=tuple([self._warning(warning) for warning in commit.warnings]),
        )

    def _merged(self, old: RedactedText, clean: CleanText) -> RedactedText:
        withheld = old.withheld or clean.withheld
        changed = bool(clean.removals) or clean.withheld is not None
        return replace(
            old,
            seal=SEAL,
            text=MARKER if withheld is not None else clean.text,
            removals=_joined(old.removals, clean.removals),
            untrusted_instructions=old.untrusted_instructions or clean.untrusted_instructions,
            altered=old.altered or clean.altered,
            truncation=self._limit(old.truncation),
            original_size=None if changed else old.original_size,
            withheld=withheld,
        )

    def _message(self, old: RedactedText) -> RedactedText:
        cut = (
            None
            if old.truncation is None
            else LimitRecord(LimitKind.MESSAGE_SIZE, old.truncation.value, "")
        )
        return self._merged(old, self._cleaner.message(Message(old.text, truncation=cut)))

    def _short(self, old: RedactedText, field: str) -> RedactedText:
        return self._merged(old, self._cleaner.short(old.text, field))

    def _identity(self, old: RedactedIdentity) -> RedactedIdentity:
        return replace(
            old,
            seal=SEAL,
            name=self._short(old.name, "person_name"),
            email=self._short(old.email, "email"),
        )

    def _person(self, old: RedactedPerson) -> RedactedPerson:
        return replace(
            old, seal=SEAL, raw=self._identity(old.raw), mapped=self._identity(old.mapped)
        )

    def _name(self, old: SafeName | None) -> SafeName | None:
        if old is None or old.hidden:
            return old
        found = self._cleaner.name(old.identifier, old.text, old.text.encode(), False)
        if not found.hidden:
            return replace(old, seal=SEAL, untrusted_instructions=found.untrusted_instructions)
        fingerprint = old.fingerprint or found.fingerprint
        return replace(found, seal=SEAL, fingerprint=fingerprint, altered=old.altered)

    def _change(self, old: RedactedFileChange) -> RedactedFileChange:
        return replace(
            old,
            seal=SEAL,
            old_path=self._name(old.old_path),
            new_path=self._name(old.new_path),
        )

    def _limit(self, old: RedactedLimit | None) -> RedactedLimit | None:
        if old is None:
            return None
        return replace(old, seal=SEAL, affected=self._short(old.affected, "affected"))

    def _warning(self, old: RedactedWarning) -> RedactedWarning:
        return replace(old, seal=SEAL, message=self._short(old.message, "warning"))
