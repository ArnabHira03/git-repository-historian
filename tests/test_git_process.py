from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from git_repository_historian.models import LimitKind, ObjectFormat
from git_repository_historian.reader.errors import (
    BusyError,
    LimitReachedError,
    OperationCancelledError,
    RequestError,
)
from git_repository_historian.reader.git import (
    CancelToken,
    GitExecutable,
    GitRunner,
    batch_object_records,
    batch_path_records,
    cmd_cat_file_batch,
    cmd_diff_tree_patches_stdin,
    cmd_log_commits,
    cmd_patch_id,
    cmd_rev_list,
    cmd_snapshot_refs,
    find_git,
    revision_lines,
)
from git_repository_historian.reader.git import PatchIdMode as Mode
from git_repository_historian.reader.limits import Limits
from tests.conftest import TestRepo

SHA1 = ObjectFormat.SHA1
FAST = Limits(terminate_grace_seconds=0.3, busy_wait_seconds=0.2)


def gone(pid: int, wait: float = 3.0) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def read_pids(path: Path, count: int = 1, wait: float = 3.0) -> list[int]:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if path.exists():
            lines = path.read_text().split()
            if len(lines) >= count:
                return [int(line) for line in lines]
        time.sleep(0.01)
    raise AssertionError("fake git did not start")


def stubborn_git(folder: Path) -> tuple[GitExecutable, Path]:
    pids = folder / "pids"
    script = folder / "stubborn-git"
    script.write_text(
        "#!/bin/sh\n"
        "trap '' TERM\n"
        "/usr/bin/sleep 600 &\n"
        f'echo $! >> "{pids}"\n'
        f'echo $$ >> "{pids}"\n'
        "wait\n"
    )
    script.chmod(0o700)
    return GitExecutable(script, (2, 56, 1)), pids


def python_git(folder: Path, body: str) -> GitExecutable:
    script = folder / "py-git"
    script.write_text(f"#!{os.path.realpath(sys.executable)} -I\nimport os, sys, time\n{body}")
    script.chmod(0o700)
    return GitExecutable(script, (2, 56, 1))


@pytest.fixture
def git_dir(repo: TestRepo) -> Path:
    return repo.path / ".git"


def test_timeout_stops_stubborn_process(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    started = time.monotonic()
    with pytest.raises(LimitReachedError) as caught:
        runner.run(cmd_snapshot_refs(), operation="refs", timeout=0.3)
    elapsed = time.monotonic() - started
    assert caught.value.kind is LimitKind.COMMAND_TIME
    assert caught.value.operation == "refs"
    assert 0.3 <= elapsed < 3
    for pid in read_pids(pids_file, 2):
        assert gone(pid)
    assert runner.free_slots == 2


def test_cancel_from_another_thread(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    token = CancelToken()
    timer = threading.Timer(0.3, token.cancel)
    timer.start()
    started = time.monotonic()
    with pytest.raises(OperationCancelledError):
        runner.run(cmd_snapshot_refs(), operation="t", cancel=token)
    assert time.monotonic() - started < 2
    assert token.cancelled
    for pid in read_pids(pids_file, 2):
        assert gone(pid)
    assert runner.free_slots == 2


def test_cancel_before_start(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    token = CancelToken()
    token.cancel()
    with pytest.raises(OperationCancelledError):
        runner.run(cmd_snapshot_refs(), operation="t", cancel=token)
    assert not pids_file.exists()
    assert runner.free_slots == 2


def test_output_limit(repo: TestRepo) -> None:
    head = repo.commit_file("big", b"x" * 300_000)
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    with pytest.raises(LimitReachedError) as caught:
        runner.run(
            cmd_cat_file_batch(),
            operation="t",
            stdin=batch_path_records([(head, "big")], SHA1),
            max_output=100_000,
        )
    assert caught.value.kind is LimitKind.COMMAND_OUTPUT
    assert caught.value.limit is not None and caught.value.limit.value == 100_000
    assert runner.free_slots == 2


def test_stderr_is_capped_keeping_start(tmp_path: Path, git_dir: Path) -> None:
    git = python_git(
        tmp_path,
        "sys.stderr.write('S' + 'e' * 300000)\nsys.stderr.flush()\nsys.stdout.write('ok')\n",
    )
    runner = GitRunner(git, git_dir, limits=Limits(), safe_directories=())
    result = runner.run(cmd_snapshot_refs(), operation="t")
    assert result.stdout == b"ok"
    assert len(result.stderr) == Limits().error_output_bytes
    assert result.stderr.startswith(b"See")


def test_nonzero_exit_is_returned(tmp_path: Path, git_dir: Path) -> None:
    git = python_git(tmp_path, "sys.stderr.write('secret file content')\nsys.exit(128)\n")
    runner = GitRunner(git, git_dir, limits=Limits(), safe_directories=())
    result = runner.run(cmd_snapshot_refs(), operation="t")
    assert result.returncode == 128
    assert not result.ok


def test_error_messages_omit_stderr(tmp_path: Path, git_dir: Path) -> None:
    git = python_git(
        tmp_path,
        "sys.stderr.write('secret file content')\nsys.stderr.flush()\ntime.sleep(30)\n",
    )
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    with pytest.raises(LimitReachedError) as caught:
        runner.run(cmd_snapshot_refs(), operation="t", timeout=0.3)
    assert "secret" not in str(caught.value)


def test_memory_limit_applied(tmp_path: Path, git_dir: Path) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("RLIMIT_DATA is applied on Linux only")
    git = python_git(
        tmp_path,
        "import resource\ntime.sleep(0.3)\nprint(resource.getrlimit(resource.RLIMIT_DATA)[0])\n",
    )
    limits = Limits(git_memory_bytes=900 * 1024 * 1024)
    runner = GitRunner(git, git_dir, limits=limits, safe_directories=())
    result = runner.run(cmd_snapshot_refs(), operation="t")
    assert int(result.stdout) == 900 * 1024 * 1024


def test_own_session(tmp_path: Path, git_dir: Path) -> None:
    git = python_git(tmp_path, "print(os.getsid(0) == os.getpid(), os.getpgid(0) == os.getpid())\n")
    runner = GitRunner(git, git_dir, limits=Limits(), safe_directories=())
    assert runner.run(cmd_snapshot_refs(), operation="t").stdout == b"True True\n"


def test_stdin_closed_when_unused(tmp_path: Path, git_dir: Path) -> None:
    git = python_git(tmp_path, "print(repr(sys.stdin.read()))\n")
    runner = GitRunner(git, git_dir, limits=Limits(), safe_directories=())
    assert runner.run(cmd_snapshot_refs(), operation="t").stdout == b"''\n"


def test_abandoned_stream_leaves_no_process(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    stream = runner.stream(cmd_snapshot_refs(), operation="t")
    with pytest.raises(ValueError, match="caller"), stream:
        assert runner.free_slots == 1
        pids = read_pids(pids_file, 2)
        raise ValueError("caller failed")
    for pid in pids:
        assert gone(pid)
    assert runner.free_slots == 2
    with pytest.raises(StopIteration):
        next(stream)


def test_stream_close_stops_real_git(repo: TestRepo) -> None:
    for index in range(30):
        repo.commit_file("f", f"{index}\n" * 5000)
    head = repo.rev()
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    with runner.stream(
        cmd_log_commits(), operation="t", stdin=[revision_lines([head], SHA1)]
    ) as stream:
        pid = stream.pids[0]
        assert next(stream)
        stream.close()
        assert gone(pid)
        assert runner.free_slots == 2
        assert list(stream) == []
    assert stream.returncode is not None
    assert not stream.finished


def test_stream_requires_with(repo: TestRepo) -> None:
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    stream = runner.stream(cmd_snapshot_refs(), operation="t")
    with pytest.raises(RuntimeError):
        next(stream)
    assert runner.free_slots == 2


def test_stream_completes(repo: TestRepo) -> None:
    head = repo.commit_file("a", "a\n")
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    with runner.stream(cmd_snapshot_refs(), operation="t") as stream:
        data = b"".join(stream)
    assert head.encode() in data
    assert stream.finished
    assert stream.returncode == 0
    assert stream.stderr == b""


def test_stream_input_checked_lazily(tmp_path: Path, repo: TestRepo) -> None:
    head = repo.commit_file("a", "a\n")
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())

    def lines() -> Iterator[bytes]:
        yield head.encode()[:10]
        yield head.encode()[10:] + b"\n"
        yield b"--all\n"

    with (
        pytest.raises(RequestError),
        runner.stream(cmd_rev_list(), operation="t", stdin=lines()) as s,
    ):
        b"".join(s)
    assert runner.free_slots == 2

    def good() -> Iterator[bytes]:
        yield head.encode()[:10]
        yield head.encode()[10:] + b"\n"

    with runner.stream(cmd_rev_list(), operation="t", stdin=good()) as stream:
        assert b"".join(stream) == head.encode() + b"\n"


def test_slow_consumer_does_not_time_out(repo: TestRepo) -> None:
    head = repo.commit_file("big", b"y" * (1024 * 1024))
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    total = 0
    started = time.monotonic()
    with runner.stream(
        cmd_cat_file_batch(),
        operation="t",
        stdin=[batch_path_records([(head, "big")], SHA1)],
        timeout=0.8,
    ) as stream:
        for chunk in stream:
            total += len(chunk)
            time.sleep(0.1)
    assert time.monotonic() - started > 0.8
    assert total > 1024 * 1024
    assert stream.returncode == 0


def test_stream_timeout_is_bulk_limit(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    with (
        pytest.raises(LimitReachedError) as caught,
        runner.stream(cmd_snapshot_refs(), operation="t", timeout=0.2) as stream,
    ):
        list(stream)
    assert caught.value.kind is LimitKind.BULK_TIME
    for pid in read_pids(pids_file, 2):
        assert gone(pid)


def test_third_request_with_two_streams_is_busy(tmp_path: Path, git_dir: Path) -> None:
    git, pids_file = stubborn_git(tmp_path)
    runner = GitRunner(git, git_dir, limits=FAST, safe_directories=())
    other = runner.with_mailmap("a" * 40)
    with (
        runner.stream(cmd_snapshot_refs(), operation="a"),
        other.stream(cmd_snapshot_refs(), operation="b"),
    ):
        assert runner.free_slots == 0
        started = time.monotonic()
        with pytest.raises(BusyError) as caught:
            runner.run(cmd_snapshot_refs(), operation="c")
        assert time.monotonic() - started >= 0.2
        assert caught.value.kind is LimitKind.PROCESS_SLOTS
    assert runner.free_slots == 2
    for pid in read_pids(pids_file, 4):
        assert gone(pid)


def test_pipeline_takes_two_slots_together(tmp_path: Path, repo: TestRepo) -> None:
    head = repo.commit_file("a", "a\n")
    git, _pids = stubborn_git(tmp_path)
    blocker = GitRunner(git, repo.path / ".git", limits=FAST, safe_directories=())
    with blocker.stream(cmd_snapshot_refs(), operation="a"):
        with pytest.raises(BusyError):
            blocker.pipeline(
                cmd_diff_tree_patches_stdin(),
                cmd_patch_id(Mode.STABLE),
                operation="p",
                stdin=f"{head}\n".encode(),
            )
        assert blocker.free_slots == 1
    assert blocker.free_slots == 2


def test_slot_released_when_waiting_stream_finishes(tmp_path: Path, repo: TestRepo) -> None:
    head = repo.commit_file("a", "a\n")
    limits = Limits(git_processes=1, busy_wait_seconds=5)
    runner = GitRunner(find_git(), repo.path / ".git", limits=limits, safe_directories=())
    results: list[bytes] = []
    with runner.stream(cmd_snapshot_refs(), operation="a") as stream:
        worker = threading.Thread(
            target=lambda: results.append(
                runner.run(
                    cmd_cat_file_batch(),
                    operation="b",
                    stdin=batch_object_records([head], SHA1),
                ).stdout
            )
        )
        worker.start()
        time.sleep(0.2)
        assert not results
        b"".join(stream)
    worker.join(5)
    assert results and results[0].startswith(head.encode())
    assert runner.free_slots == 1


def test_start_failure_frees_slot(tmp_path: Path, git_dir: Path) -> None:
    runner = GitRunner(
        GitExecutable(tmp_path / "missing-git", (2, 56, 1)),
        git_dir,
        limits=Limits(),
        safe_directories=(),
    )
    with pytest.raises(Exception, match="could not be started"):
        runner.run(cmd_snapshot_refs(), operation="t")
    assert runner.free_slots == 2


def test_no_leftover_threads_or_fds(repo: TestRepo) -> None:
    head = repo.commit_file("a", "a\n")
    runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    threads = threading.active_count()
    fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0
    for _ in range(20):
        runner.run(cmd_snapshot_refs(), operation="t")
        with runner.stream(cmd_rev_list(), operation="t", stdin=[f"{head}\n".encode()]) as s:
            b"".join(s)
    assert threading.active_count() == threads
    if fds:
        assert len(os.listdir("/proc/self/fd")) == fds
