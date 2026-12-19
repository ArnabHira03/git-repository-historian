from __future__ import annotations

import os
import re

from git_repository_historian.models import ObjectFormat
from git_repository_historian.reader.errors import RequestError

HEX_DIGITS = frozenset("0123456789abcdef")
HEX_BYTES = frozenset(b"0123456789abcdef")
OBJECT_ID_LENGTHS = frozenset(fmt.hex_length for fmt in ObjectFormat)
MAX_REVISION_LENGTH = 4096
MAX_PATH_LENGTH = 65536
MAX_LINE_NUMBER = 1_000_000_000
REF_FORBIDDEN = frozenset(" ~^:?*[\\")
REVISION_STEPS = re.compile(r"(?:~[0-9]{0,6}|\^[0-9]{0,6}|\^\{commit\}|\^\{\})*")


def _has_control(text: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in text)


def check_object_id(value: str, fmt: ObjectFormat) -> str:
    if (
        not isinstance(value, str)
        or len(value) != fmt.hex_length
        or not HEX_DIGITS.issuperset(value)
    ):
        raise RequestError(f"not a full {fmt.value} object ID")
    return value


def check_any_object_id(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) not in OBJECT_ID_LENGTHS
        or not HEX_DIGITS.issuperset(value)
    ):
        raise RequestError("not a full object ID")
    return value


def is_object_id_bytes(value: bytes) -> bool:
    return len(value) in OBJECT_ID_LENGTHS and HEX_BYTES.issuperset(value)


def check_revision_text(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise RequestError("revision is empty")
    if len(value) > MAX_REVISION_LENGTH:
        raise RequestError("revision is too long")
    if _has_control(value):
        raise RequestError("revision contains control characters")
    if value.startswith("-"):
        raise RequestError("revision looks like an option")
    if value.startswith("^"):
        raise RequestError("revision is an exclusion")
    if ":" in value:
        raise RequestError("revision contains a path or text search")
    if "^{/" in value:
        raise RequestError("revision contains a text search")
    if ".." in value:
        raise RequestError("revision is a range")
    if "@{" in value:
        raise RequestError("revision contains a reflog or upstream expression")
    return value


def split_revision(value: str) -> tuple[str, str]:
    text = check_revision_text(value)
    index = next((i for i, char in enumerate(text) if char in "~^"), len(text))
    base, steps = text[:index], text[index:]
    if not base:
        raise RequestError("revision has no starting name")
    if base == "@":
        base = "HEAD"
    if REVISION_STEPS.fullmatch(steps) is None:
        raise RequestError("revision contains unsupported steps")
    return base, steps


def check_ref_name(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise RequestError("reference name is empty")
    if value != "HEAD" and not value.startswith("refs/"):
        raise RequestError("reference name must be HEAD or start with refs/")
    if len(value) > MAX_REVISION_LENGTH or _has_control(value):
        raise RequestError("reference name contains control characters")
    if REF_FORBIDDEN.intersection(value) or ".." in value or "@{" in value:
        raise RequestError("reference name contains forbidden characters")
    if value.endswith(("/", ".", ".lock")) or "//" in value or "/." in value:
        raise RequestError("reference name is malformed")
    return value


def check_repo_path(value: str | bytes) -> bytes:
    if isinstance(value, str):
        raw = os.fsencode(value)
    elif isinstance(value, bytes):
        raw = value
    else:
        raise RequestError("path must be text or bytes")
    if not raw:
        raise RequestError("path is empty")
    if len(raw) > MAX_PATH_LENGTH:
        raise RequestError("path is too long")
    if b"\0" in raw:
        raise RequestError("path contains NUL")
    if raw.startswith(b"/"):
        raise RequestError("path is absolute")
    for part in raw.split(b"/"):
        if part in (b"", b".", b".."):
            raise RequestError("path contains an empty, '.' or '..' component")
    return raw


def check_int(value: int, *, minimum: int, maximum: int, name: str) -> int:
    if type(value) is not int:
        raise RequestError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise RequestError(f"{name} is out of range")
    return value


def check_line_range(start: int, end: int) -> tuple[int, int]:
    first = check_int(start, minimum=1, maximum=MAX_LINE_NUMBER, name="start line")
    last = check_int(end, minimum=1, maximum=MAX_LINE_NUMBER, name="end line")
    if last < first:
        raise RequestError("end line is before start line")
    return first, last
