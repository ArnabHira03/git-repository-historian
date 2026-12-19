from __future__ import annotations

import copy
import hashlib
import hmac
import itertools
import os
import pickle
import stat
from pathlib import Path

import pytest

from git_repository_historian.redaction import fingerprints
from git_repository_historian.redaction.errors import (
    KeyMissingError,
    KeyRefusedError,
    KeyStoreError,
)
from git_repository_historian.redaction.fingerprints import (
    Fingerprinter,
    KeyStore,
    default_key_folder,
    ref_identifier,
)
from git_repository_historian.redaction.models import IdentifierType

KEY = bytes(range(32))


@pytest.fixture
def store(tmp_path: Path) -> KeyStore:
    return KeyStore(tmp_path / "data" / "keys", outside=[tmp_path / "repo"])


def key_file(tmp_path: Path, repository_id: str) -> Path:
    return tmp_path / "data" / "keys" / repository_id


def test_fingerprint_format_is_fixed() -> None:
    message = b"".join(
        len(part).to_bytes(8, "big") + part for part in (b"1", b"path", b"secret/\xff")
    )
    expected = hmac.new(KEY, message, hashlib.sha256).hexdigest()
    assert Fingerprinter(KEY).fingerprint(IdentifierType.PATH, b"secret/\xff") == expected


def test_types_names_and_keys_give_different_fingerprints() -> None:
    names = [b"", b"a", b"ab", b"b", b"caf\xe9", b"caf\xea", "caf\ufffd".encode()]
    found = [
        Fingerprinter(key).fingerprint(identifier, name)
        for key, identifier, name in itertools.product((KEY, bytes(32)), IdentifierType, names)
    ]
    assert len(set(found)) == len(found)


def test_matches() -> None:
    printer = Fingerprinter(KEY)
    value = printer.fingerprint(IdentifierType.BRANCH, b"refs/heads/x")
    assert printer.matches(value, IdentifierType.BRANCH, b"refs/heads/x")
    assert not printer.matches(value, IdentifierType.TAG, b"refs/heads/x")
    assert not printer.matches(value, IdentifierType.BRANCH, b"refs/heads/y")
    assert not printer.matches("[REDACTED]", IdentifierType.BRANCH, b"refs/heads/x")
    assert not printer.matches("\u00e9" * 64, IdentifierType.BRANCH, b"refs/heads/x")


def test_key_does_not_leave_the_fingerprinter() -> None:
    printer = Fingerprinter(KEY)
    assert KEY.hex() not in repr(printer)
    for action in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            action(printer)


@pytest.mark.parametrize("key", [b"", KEY[:-1], KEY + b"x", "k" * 32])
def test_wrong_key_length_is_refused(key: bytes) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        Fingerprinter(key)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (b"refs/heads/a", IdentifierType.BRANCH),
        (b"refs/remotes/origin/a", IdentifierType.REMOTE_BRANCH),
        (b"refs/tags/a", IdentifierType.TAG),
        (b"refs/stash", IdentifierType.OTHER_REF),
        (b"HEAD", IdentifierType.OTHER_REF),
    ],
)
def test_ref_identifier(name: bytes, expected: IdentifierType) -> None:
    assert ref_identifier(name) is expected


def test_created_key_is_private_and_stable(store: KeyStore, tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        first = store.create()
    finally:
        os.umask(old)
    second = store.create()
    path = key_file(tmp_path, first)
    assert len(path.read_bytes()) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    value = store.load(first).fingerprint(IdentifierType.PATH, b"a")
    assert store.load(first).fingerprint(IdentifierType.PATH, b"a") == value
    assert store.load(second).fingerprint(IdentifierType.PATH, b"a") != value


def test_missing_key(store: KeyStore, tmp_path: Path) -> None:
    with pytest.raises(KeyMissingError):
        store.load("0" * 32)
    repository_id = store.create()
    key_file(tmp_path, repository_id).unlink()
    with pytest.raises(KeyMissingError) as caught:
        store.load(repository_id)
    assert caught.value.__context__ is None


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o601])
def test_shared_key_file_is_refused(store: KeyStore, tmp_path: Path, mode: int) -> None:
    repository_id = store.create()
    key_file(tmp_path, repository_id).chmod(mode)
    with pytest.raises(KeyRefusedError, match="other users"):
        store.load(repository_id)


def test_shared_key_folder_is_refused(store: KeyStore, tmp_path: Path) -> None:
    repository_id = store.create()
    (tmp_path / "data" / "keys").chmod(0o750)
    with pytest.raises(KeyRefusedError, match="other users"):
        store.load(repository_id)
    with pytest.raises(KeyRefusedError, match="other users"):
        store.create()


def test_other_owner_is_refused(store: KeyStore, monkeypatch: pytest.MonkeyPatch) -> None:
    repository_id = store.create()
    other = os.getuid() + 1
    monkeypatch.setattr(fingerprints.os, "getuid", lambda: other)
    with pytest.raises(KeyRefusedError, match="another user"):
        store.load(repository_id)


@pytest.mark.parametrize("content", [b"", KEY[:-1], KEY + b"\n"])
def test_damaged_key_is_refused(store: KeyStore, tmp_path: Path, content: bytes) -> None:
    repository_id = store.create()
    key_file(tmp_path, repository_id).write_bytes(content)
    with pytest.raises(KeyRefusedError, match="damaged"):
        store.load(repository_id)


@pytest.mark.parametrize("kind", ["link", "folder", "pipe"])
def test_key_that_is_not_a_file_is_refused(store: KeyStore, tmp_path: Path, kind: str) -> None:
    repository_id = store.create()
    path = key_file(tmp_path, repository_id)
    moved = tmp_path / "moved"
    path.rename(moved)
    if kind == "link":
        path.symlink_to(moved)
    elif kind == "folder":
        path.mkdir(mode=0o700)
    else:
        os.mkfifo(path, 0o600)
    with pytest.raises(KeyRefusedError, match="regular file"):
        store.load(repository_id)


@pytest.mark.parametrize(
    "repository_id", ["", "../" + "0" * 29, "A" * 32, "0" * 31, "0" * 32 + "\n"]
)
def test_bad_repository_id_is_refused(store: KeyStore, repository_id: str) -> None:
    with pytest.raises(KeyRefusedError, match="not valid"):
        store.load(repository_id)


def test_key_folder_in_the_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "alias").symlink_to(repo)
    for folder in (repo, repo / "keys", tmp_path / "alias" / "keys"):
        with pytest.raises(KeyRefusedError, match="must not hold keys"):
            KeyStore(folder, outside=[repo])
    KeyStore(tmp_path / "repository-keys", outside=[repo])


def test_failed_write_leaves_no_key(
    store: KeyStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create()

    def fail(file: int) -> None:
        raise OSError("raw detail")

    monkeypatch.setattr(fingerprints.os, "fsync", fail)
    with pytest.raises(KeyStoreError, match="could not be saved") as caught:
        store.create()
    assert caught.value.__context__ is None
    assert len(list((tmp_path / "data" / "keys").iterdir())) == 1


def test_default_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    expected = tmp_path / ".local" / "share" / "git-repository-historian" / "keys"
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert default_key_folder() == expected
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    assert default_key_folder() == expected
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert default_key_folder() == tmp_path / "xdg" / "git-repository-historian" / "keys"


def test_deleted_key_is_gone(store: KeyStore, tmp_path: Path) -> None:
    first, second = store.create(), store.create()
    store.delete(first)
    store.delete(first)
    with pytest.raises(KeyMissingError):
        store.load(first)
    store.load(second)
    with pytest.raises(KeyRefusedError):
        store.delete("../user")
