from __future__ import annotations

import errno
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any, Final

MAXIMUM_FILE_BYTES: Final = 1024 * 1024

_READ_FLAGS: Final = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
_LINE: Final = re.compile(r"line (\d+)")


def read_settings_file(path: Path, error: type[Exception]) -> str | None:
    if not os.path.lexists(path):
        return None
    name = path.name
    failure = f"{name} could not be read"
    try:
        file = os.open(os.path.realpath(path), _READ_FLAGS)
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode):
                raise OSError(errno.EINVAL, "not a regular file")
            if info.st_uid not in (0, os.getuid()) or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                failure = f"{name} can be changed by other users"
                raise OSError(errno.EPERM, "refused")
            if info.st_size > MAXIMUM_FILE_BYTES:
                failure = f"{name} is too large"
                raise OSError(errno.EFBIG, "refused")
            with os.fdopen(os.dup(file), "rb") as stream:
                data = stream.read(MAXIMUM_FILE_BYTES + 1)
            if len(data) > MAXIMUM_FILE_BYTES:
                failure = f"{name} is too large"
                raise OSError(errno.EFBIG, "refused")
            return data.decode("utf-8")
        finally:
            os.close(file)
    except (OSError, UnicodeDecodeError):
        pass
    raise error(failure)


def parse_settings_table(
    content: str, *, file: str, table: str, keys: frozenset[str], error: type[Exception]
) -> dict[str, Any]:
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as problem:
        line = _LINE.search(str(problem))
        where = f" (line {line.group(1)})" if line else ""
        raise error(f"{file} is not valid TOML{where}") from None
    except RecursionError:
        raise error(f"{file} is not valid TOML") from None
    for key in data:
        if key != table:
            raise error(f"{file} has an unknown key: {key}")
    found = data.get(table, {})
    if not isinstance(found, dict):
        raise error(f"{table} must be a table")
    for key in found:
        if key not in keys:
            raise error(f"{file} has an unknown key: {table}.{key}")
    return found
