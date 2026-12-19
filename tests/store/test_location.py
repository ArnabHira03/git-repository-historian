from __future__ import annotations

import os
import stat
import subprocess
import threading
from pathlib import Path

import pytest

from git_repository_historian.store.errors import (
    IndexBusyError,
    IndexDamagedError,
    IndexRefusedError,
)
from git_repository_historian.store.location import Current, IndexFolder

ID = "a" * 32


@pytest.fixture
def folder(tmp_path: Path) -> IndexFolder:
    return IndexFolder(tmp_path / "indexes", tmp_path / "repo" / ".git", [tmp_path / "repo"])


def switched(folder: IndexFolder) -> str:
    name = folder.new_database()
    folder.switch(Current(name, ID))
    return name


def test_everything_is_private(folder: IndexFolder) -> None:
    with folder.writer(0):
        name = switched(folder)
    assert folder.current() == Current(name, ID)
    for path in (folder.path, *folder.path.iterdir()):
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


@pytest.mark.parametrize("inside", [".", "sub/indexes"])
def test_folder_in_the_repository_is_refused(tmp_path: Path, inside: str) -> None:
    with pytest.raises(IndexRefusedError):
        IndexFolder(tmp_path / inside, tmp_path / ".git", [tmp_path])


def test_default_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    found = IndexFolder(None, tmp_path / ".git", [])
    assert found.path.parent == tmp_path / "data" / "git-repository-historian" / "indexes"


def test_links_to_one_folder_share_an_index(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real")
    first, second = (IndexFolder(tmp_path / "i", tmp_path / n, []) for n in ("real", "link"))
    assert first.path == second.path
    assert IndexFolder(tmp_path / "i", tmp_path / "other", []).path != first.path


@pytest.mark.parametrize("target", ["folder", "root", "current", "lock"])
def test_shared_files_are_refused(folder: IndexFolder, target: str) -> None:
    with folder.writer(0):
        switched(folder)
    path = {"folder": folder.path, "root": folder.path.parent}.get(target, folder.path / target)
    path.chmod(path.stat().st_mode | 0o040)
    with pytest.raises(IndexRefusedError), folder.writer(0):
        folder.current()


def test_linked_folder_is_refused(folder: IndexFolder, tmp_path: Path) -> None:
    folder.path.parent.mkdir(mode=0o700)
    (tmp_path / "elsewhere").mkdir(mode=0o700)
    folder.path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(IndexRefusedError), folder.writer(0):
        pass


def test_other_owner_is_refused(folder: IndexFolder, monkeypatch: pytest.MonkeyPatch) -> None:
    with folder.writer(0):
        pass
    monkeypatch.setattr(os, "getuid", lambda: 12345)
    with pytest.raises(IndexRefusedError):
        folder.exists()


@pytest.mark.parametrize("content", [b"", b"x", b"[]", b'{"name": "../x", "repository_id": "a"}'])
def test_damaged_pointer_is_reported(folder: IndexFolder, content: bytes) -> None:
    with folder.writer(0):
        switched(folder)
    (folder.path / "current").write_bytes(content)
    with pytest.raises(IndexDamagedError):
        folder.current()


def test_one_writer_at_a_time(folder: IndexFolder) -> None:
    calls: list[int] = []
    with (
        folder.writer(0),
        pytest.raises(IndexBusyError),
        folder.writer(0.2, lambda: calls.append(1)),
    ):
        pass
    assert calls
    with folder.writer(0):
        pass


def test_waiting_writer_continues(folder: IndexFolder) -> None:
    waiting = threading.Event()
    done: list[int] = []

    def second() -> None:
        with folder.writer(10, waiting.set):
            done.append(1)

    with folder.writer(0):
        worker = threading.Thread(target=second)
        worker.start()
        assert waiting.wait(5)
        assert not done
    worker.join(5)
    assert done == [1]


def test_lock_is_released_when_a_process_dies(folder: IndexFolder) -> None:
    with folder.writer(0):
        pass
    code = (
        "import fcntl, os, sys; fcntl.flock(os.open(sys.argv[1], 2), 2); "
        "print(1, flush=True); input()"
    )
    process = subprocess.Popen(
        ["python3", "-c", code, str(folder.path / "lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    process.stdout.readline()
    with pytest.raises(IndexBusyError), folder.writer(0):
        pass
    process.kill()
    process.communicate()
    with folder.writer(0):
        pass


def test_file_in_use_is_deleted_later(folder: IndexFolder) -> None:
    with folder.writer(0):
        old = switched(folder)
    with folder.reading() as held:
        assert held is not None and held.name == old
        with folder.writer(0):
            new = switched(folder)
            folder.clean(new)
            assert folder.file(old).exists()
    with folder.writer(0):
        folder.clean(new)
    assert not list(folder.path.glob(f"{old}.*"))
    assert folder.file(new).exists()


def test_writer_after_deletion_starts_again(folder: IndexFolder) -> None:
    waiting = threading.Event()
    seen: list[bool] = []

    def second() -> None:
        with folder.writer(10, waiting.set):
            seen.append(folder.path.is_dir())

    with folder.writer(0):
        switched(folder)
        worker = threading.Thread(target=second)
        worker.start()
        assert waiting.wait(5)
        folder.remove_all()
    worker.join(5)
    assert seen == [True]
    assert folder.current() is None
