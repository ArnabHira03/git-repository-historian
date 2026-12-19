from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from git_repository_historian.reader.access import check_access
from git_repository_historian.reader.errors import AccessRefusedError
from git_repository_historian.reader.limits import Limits
from tests.conftest import TestRepo
from tests.test_access import RecordingReader, add_config, committed

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="inotify is Linux only"
)

IN_ACCESS = 0x00000001
IN_OPEN = 0x00000020
IN_CLOSE_NOWRITE = 0x00000010


class Inotify:
    def __init__(self) -> None:
        self.libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            pytest.skip("inotify unavailable")

    def watch_tree(self, root: Path) -> None:
        for folder, _, _ in os.walk(root):
            mask = IN_ACCESS | IN_OPEN | IN_CLOSE_NOWRITE
            if self.libc.inotify_add_watch(self.fd, os.fsencode(folder), mask) < 0:
                pytest.skip("inotify watch failed")

    def drain(self) -> bytes:
        collected = b""
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except BlockingIOError:
                return collected
            if not chunk:
                return collected
            collected += chunk

    def close(self) -> None:
        os.close(self.fd)


@pytest.fixture
def inotify() -> Iterator[Inotify]:
    watcher = Inotify()
    yield watcher
    watcher.close()


def test_refused_destinations_never_opened(
    make_repo: Callable[..., TestRepo],
    git_env: dict[str, str],
    tmp_path: Path,
    inotify: Inotify,
):
    reader = RecordingReader(git_env)
    repo = committed(make_repo)
    out = (tmp_path / "out").resolve()
    (out / "objects" / "info").mkdir(parents=True)
    (out / "objects" / "info" / "alternates").write_text(f"{out / 'more'}\n")
    (out / "more").mkdir()
    (out / "linked").mkdir()
    (out / "linked" / "file").write_text("x")
    (out / "inc.config").write_text("[user]\n\tname = x\n")
    (out / "mailmap").write_text("A <a@example.com>\n")
    (repo.path / ".git" / "objects" / "info" / "alternates").write_text(f"{out / 'objects'}\n")
    (repo.path / ".git" / "linked").symlink_to(out / "linked")
    add_config(repo, "include.path", str(out / "inc.config"))
    add_config(repo, "mailmap.file", str(out / "mailmap"))
    inotify.watch_tree(out)
    inotify.drain()

    with pytest.raises(AccessRefusedError) as info:
        check_access(repo.path, [], reader, limits=Limits())
    assert len(info.value.references) == 4
    assert inotify.drain() == b""

    allowed = [out / "objects", out / "linked", out / "inc.config", out / "mailmap"]
    with pytest.raises(AccessRefusedError) as info:
        check_access(repo.path, allowed, reader, limits=Limits())
    assert [r.destination for r in info.value.references] == [str(out / "more")]
    assert inotify.drain() != b""
