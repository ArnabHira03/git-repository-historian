from __future__ import annotations

import errno
import hashlib
import hmac
import os
import re
import secrets
import stat
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final, NoReturn

from git_repository_historian.redaction.errors import (
    KeyMissingError,
    KeyRefusedError,
    KeyStoreError,
    UserKeyMissingError,
)
from git_repository_historian.redaction.models import IdentifierType

FINGERPRINT_VERSION: Final = 1
KEY_BYTES: Final = 32
USER_KEY: Final = "user"
APPLICATION_FOLDER: Final = "git-repository-historian"

_REPOSITORY_ID: Final = re.compile(r"[0-9a-f]{32}")
_FINGERPRINT: Final = re.compile(r"[0-9a-f]{64}")
_OTHERS: Final = stat.S_IRWXG | stat.S_IRWXO
_FOLDER_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC

_REF_TYPES: Final[tuple[tuple[bytes, IdentifierType], ...]] = (
    (b"refs/heads/", IdentifierType.BRANCH),
    (b"refs/remotes/", IdentifierType.REMOTE_BRANCH),
    (b"refs/tags/", IdentifierType.TAG),
)


def ref_identifier(name: bytes) -> IdentifierType:
    for prefix, identifier in _REF_TYPES:
        if name.startswith(prefix):
            return identifier
    return IdentifierType.OTHER_REF


def _part(value: bytes) -> bytes:
    return len(value).to_bytes(8, "big") + value


class Fingerprinter:
    __slots__ = ("_start",)

    def __init__(self, key: bytes) -> None:
        if not isinstance(key, bytes) or len(key) != KEY_BYTES:
            raise ValueError("a fingerprint key must be 32 bytes")
        self._start = hmac.new(key, _part(str(FINGERPRINT_VERSION).encode()), hashlib.sha256)

    def __reduce__(self) -> NoReturn:
        raise TypeError("a fingerprinter cannot be copied or saved")

    def fingerprint(self, identifier: IdentifierType, name: bytes) -> str:
        return self._digest(identifier.value, name)

    def allowed_value(self, value: str) -> str:
        return self._digest("allowed_value", value.encode("utf-8", "surrogatepass"))

    def settings(self, content: str) -> str:
        return self._digest("settings", content.encode("utf-8", "surrogatepass"))

    def _digest(self, kind: str, value: bytes) -> str:
        digest = self._start.copy()
        digest.update(_part(kind.encode()))
        digest.update(_part(value))
        return digest.hexdigest()

    def matches(self, fingerprint: str, identifier: IdentifierType, name: bytes) -> bool:
        if _FINGERPRINT.fullmatch(fingerprint) is None:
            return False
        return hmac.compare_digest(fingerprint, self.fingerprint(identifier, name))


def application_data_folder() -> Path:
    configured = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = configured if configured.is_absolute() else Path.home() / ".local" / "share"
    return base / APPLICATION_FOLDER


def default_key_folder() -> Path:
    return application_data_folder() / "keys"


def _check_owner(info: os.stat_result, what: str) -> None:
    if info.st_uid != os.getuid():
        raise KeyRefusedError(f"the {what} belongs to another user")
    if stat.S_IMODE(info.st_mode) & _OTHERS:
        raise KeyRefusedError(f"the {what} can be used by other users")


class KeyStore:
    def __init__(self, folder: Path | None = None, *, outside: Iterable[Path]) -> None:
        chosen = default_key_folder() if folder is None else folder
        self._folder = Path(os.path.realpath(chosen))
        for entry in outside:
            if self._folder.is_relative_to(os.path.realpath(entry)):
                raise KeyRefusedError("the key folder is inside a folder that must not hold keys")

    def create(self) -> str:
        repository_id = secrets.token_hex(16)
        self._save(repository_id)
        return repository_id

    def load_user(self, *, create: bool) -> Fingerprinter:
        found = self._find(USER_KEY)
        if found is None and create:
            self._save(USER_KEY)
            found = self._find(USER_KEY)
        if found is None:
            raise UserKeyMissingError
        return found

    def load(self, repository_id: str) -> Fingerprinter:
        if _REPOSITORY_ID.fullmatch(repository_id) is None:
            raise KeyRefusedError("the repository ID is not valid")
        found = self._find(repository_id)
        if found is None:
            raise KeyMissingError
        return found

    def delete(self, repository_id: str) -> None:
        if _REPOSITORY_ID.fullmatch(repository_id) is None:
            raise KeyRefusedError("the repository ID is not valid")
        try:
            with self._opened() as folder:
                os.unlink(repository_id, dir_fd=folder)
                os.fsync(folder)
        except FileNotFoundError:
            return
        except OSError:
            failed = True
        else:
            failed = False
        if failed:
            raise KeyStoreError("a fingerprint key could not be deleted")

    def _save(self, name: str) -> None:
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self._opened() as folder:
                self._write(folder, name, secrets.token_bytes(KEY_BYTES))
        except OSError:
            failed = True
        else:
            failed = False
        if failed:
            raise KeyStoreError("a fingerprint key could not be saved")

    def _find(self, name: str) -> Fingerprinter | None:
        failure: KeyStoreError
        try:
            with self._opened() as folder:
                return Fingerprinter(self._read(folder, name))
        except FileNotFoundError:
            return None
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR):
                failure = KeyRefusedError("the fingerprint key is not a regular file")
            else:
                failure = KeyStoreError("the fingerprint key could not be read")
        raise failure

    @contextmanager
    def _opened(self) -> Iterator[int]:
        folder = os.open(self._folder, _FOLDER_FLAGS)
        try:
            _check_owner(os.fstat(folder), "key folder")
            yield folder
        finally:
            os.close(folder)

    @staticmethod
    def _write(folder: int, name: str, key: bytes) -> None:
        file = os.open(name, _CREATE_FLAGS, 0o600, dir_fd=folder)
        try:
            try:
                os.fchmod(file, 0o600)
                if os.write(file, key) != len(key):
                    raise OSError(errno.EIO, "short write")
                os.fsync(file)
            finally:
                os.close(file)
            os.fsync(folder)
        except BaseException:
            os.unlink(name, dir_fd=folder)
            raise

    @staticmethod
    def _read(folder: int, name: str) -> bytes:
        file = os.open(name, _READ_FLAGS, dir_fd=folder)
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode):
                raise KeyRefusedError("the fingerprint key is not a regular file")
            _check_owner(info, "fingerprint key")
            key = os.read(file, KEY_BYTES + 1)
        finally:
            os.close(file)
        if len(key) != KEY_BYTES:
            raise KeyRefusedError("the fingerprint key is damaged")
        return key
