from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from git_repository_historian.redaction.fingerprints import application_data_folder
from git_repository_historian.store.errors import (
    IndexAccessError,
    IndexBusyError,
    IndexDamagedError,
    IndexRefusedError,
)

POLL_SECONDS: Final = 0.05
CURRENT: Final = "current"
LOCK: Final = "lock"
_OTHERS: Final = stat.S_IRWXG | stat.S_IRWXO
_NAME: Final = re.compile(r"[0-9a-f]{16}")
_FILE: Final = re.compile(r"([0-9a-f]{16})\.(?:db|db-wal|db-shm|use|damaged)")
_REPOSITORY_ID: Final = re.compile(r"[0-9a-f]{32}")
_SUFFIXES: Final = ("db-wal", "db-shm", "db", "damaged", "use")
_LOCK_FLAGS: Final = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_MAXIMUM_CURRENT: Final = 4096


@dataclass(frozen=True, slots=True)
class Current:
    name: str
    repository_id: str


def _check_private(info: os.stat_result, what: str) -> None:
    if info.st_uid != os.getuid():
        raise IndexRefusedError(f"the {what} belongs to another user")
    if stat.S_IMODE(info.st_mode) & _OTHERS:
        raise IndexRefusedError(f"the {what} can be used by other users")


@contextmanager
def _access() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        refused = error.errno in (errno.ELOOP, errno.ENOTDIR)
    else:
        return
    if refused:
        raise IndexRefusedError("an index file is not a regular file")
    raise IndexAccessError


class IndexFolder:
    def __init__(self, root: Path | None, shared_folder: Path, outside: Iterable[Path]) -> None:
        chosen = application_data_folder() / "indexes" if root is None else root
        self._root = Path(os.path.realpath(chosen))
        for entry in outside:
            if self._root.is_relative_to(os.path.realpath(entry)):
                raise IndexRefusedError("the index folder is inside the analysed repository")
        real = os.fsencode(os.path.realpath(shared_folder))
        self.path = self._root / hashlib.sha256(real).hexdigest()[:32]

    def exists(self) -> bool:
        with _access():
            try:
                info = os.lstat(self.path)
            except FileNotFoundError:
                return False
        self._check_folder(self.path, info)
        return True

    def ensure(self) -> None:
        with _access():
            self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._check_folder(self._root, os.lstat(self._root))
            self.path.mkdir(mode=0o700, exist_ok=True)
            self._check_folder(self.path, os.lstat(self.path))

    @staticmethod
    def _check_folder(path: Path, info: os.stat_result) -> None:
        if not stat.S_ISDIR(info.st_mode):
            raise IndexRefusedError("the index folder is not a folder")
        _check_private(info, "index folder")

    def file(self, name: str, suffix: str = "db") -> Path:
        return self.path / f"{name}.{suffix}"

    def check_file(self, path: Path) -> None:
        with _access():
            info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise IndexRefusedError("an index file is not a regular file")
        _check_private(info, "index file")

    def new_database(self) -> str:
        name = secrets.token_hex(8)
        with _access():
            for suffix in ("use", "db"):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
                os.close(os.open(self.file(name, suffix), flags, 0o600))
        return name

    def current(self) -> Current | None:
        with _access():
            try:
                file = os.open(self.path / CURRENT, _READ_FLAGS)
            except FileNotFoundError:
                return None
            try:
                info = os.fstat(file)
                if not stat.S_ISREG(info.st_mode):
                    raise IndexRefusedError("an index file is not a regular file")
                _check_private(info, "index file")
                content = os.read(file, _MAXIMUM_CURRENT)
            finally:
                os.close(file)
        try:
            found = json.loads(content)
            name, repository_id = found["name"], found["repository_id"]
            valid = (
                _NAME.fullmatch(name) is not None
                and _REPOSITORY_ID.fullmatch(repository_id) is not None
            )
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            raise IndexDamagedError
        return Current(name, repository_id)

    def switch(self, current: Current) -> None:
        content = json.dumps({"name": current.name, "repository_id": current.repository_id})
        temporary = self.path / f"{CURRENT}.new"
        with _access():
            with suppress(FileNotFoundError):
                os.unlink(temporary)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            file = os.open(temporary, flags, 0o600)
            try:
                os.write(file, content.encode())
                os.fsync(file)
            finally:
                os.close(file)
            os.replace(temporary, self.path / CURRENT)
            self._sync_folder()

    def _sync_folder(self) -> None:
        folder = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    @contextmanager
    def writer(self, seconds: float, waiting: Callable[[], None] | None = None) -> Iterator[None]:
        end = time.monotonic() + seconds
        while True:
            self.ensure()
            file = self._try_lock(self.path / LOCK, fcntl.LOCK_EX)
            if file is not None:
                break
            if time.monotonic() >= end:
                raise IndexBusyError
            if waiting is not None:
                waiting()
            time.sleep(POLL_SECONDS)
        try:
            yield
        finally:
            os.close(file)

    def _try_lock(self, path: Path, kind: int) -> int | None:
        with _access():
            try:
                file = os.open(path, _LOCK_FLAGS, 0o600)
            except FileNotFoundError:
                return None
            try:
                _check_private(os.fstat(file), "index file")
                fcntl.flock(file, kind | fcntl.LOCK_NB)
                same = os.path.samestat(os.fstat(file), os.lstat(path))
            except (BlockingIOError, FileNotFoundError):
                same = False
            except BaseException:
                os.close(file)
                raise
            if same:
                return file
            os.close(file)
            return None

    @contextmanager
    def reading(self) -> Iterator[Current | None]:
        while True:
            current = self.current() if self.exists() else None
            if current is None:
                yield None
                return
            file = None
            if self.file(current.name, "use").exists():
                file = self._try_lock(self.file(current.name, "use"), fcntl.LOCK_SH)
            elif self.current() == current:
                raise IndexDamagedError
            if file is not None:
                if self.current() == current:
                    break
                os.close(file)
            time.sleep(POLL_SECONDS)
        try:
            yield current
        finally:
            os.close(file)

    def mark_damaged(self, name: str) -> None:
        with _access():
            os.close(os.open(self.file(name, "damaged"), _LOCK_FLAGS, 0o600))

    def is_marked_damaged(self, name: str) -> bool:
        return self.file(name, "damaged").exists()

    def clean(self, keep: str | None) -> None:
        with _access():
            names = {
                found[1] for entry in os.listdir(self.path) if (found := _FILE.fullmatch(entry))
            }
        for name in names - {keep}:
            file = self._try_lock(self.file(name, "use"), fcntl.LOCK_EX)
            if file is None:
                continue
            try:
                self.remove_database(name)
            finally:
                os.close(file)

    def remove_database(self, name: str) -> None:
        with _access():
            for suffix in _SUFFIXES:
                with suppress(FileNotFoundError):
                    os.unlink(self.file(name, suffix))

    def remove_all(self) -> None:
        with _access():
            for entry in (CURRENT, f"{CURRENT}.new"):
                with suppress(FileNotFoundError):
                    os.unlink(self.path / entry)
            for entry in os.listdir(self.path):
                if _FILE.fullmatch(entry):
                    os.unlink(self.path / entry)
            os.unlink(self.path / LOCK)
            with suppress(OSError):
                self.path.rmdir()

    def size(self) -> int:
        with _access():
            return sum(entry.stat(follow_symlinks=False).st_size for entry in os.scandir(self.path))
