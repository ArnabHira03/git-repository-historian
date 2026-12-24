from __future__ import annotations

import math
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import (
    ChosenCommit,
    CommitReading,
    GapCause,
    LimitKind,
    Reachability,
)
from git_repository_historian.reader import _chosen_commits, local
from git_repository_historian.reader.errors import (
    BusyError,
    ReaderError,
    RepositoryChangedError,
    RepositoryError,
    RequestError,
)
from git_repository_historian.reader.git import Deadline, GitCommand, GitRunner, GitStream
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo
from tests.test_local_patches import damage
from tests.test_partial_clones import KINDS, build_source, clone

ABSENT = "1" * 40
SECONDS = 30.0
FOUND = CommitReading.FOUND
MISSING = CommitReading.MISSING
UNREADABLE = CommitReading.UNREADABLE


def choose(
    path: Path | LocalGitReader, commits: Sequence[str], seconds: float = SECONDS
) -> tuple[ChosenCommit, ...]:
    reader = path if isinstance(path, LocalGitReader) else LocalGitReader(path)
    return reader.chosen_commits(reader.snapshot(), commits, seconds=seconds)


def readings(found: Sequence[ChosenCommit]) -> list[CommitReading]:
    return [commit.reading for commit in found]


def message(commit: ChosenCommit) -> str:
    assert commit.text is not None
    return commit.text.message.text


def history(repo: TestRepo, count: int) -> list[str]:
    return [repo.commit_file("a", f"{number}\n", f"change {number}") for number in range(count)]


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    used: list[str] = []
    stream, run = GitRunner.stream, GitRunner.run

    def streamed(self: GitRunner, command: GitCommand, **options: Any) -> GitStream:
        used.append(command.name)
        return stream(self, command, **options)

    def ran(self: GitRunner, command: GitCommand, **options: Any) -> Any:
        used.append(command.name)
        return run(self, command, **options)

    monkeypatch.setattr(GitRunner, "stream", streamed)
    monkeypatch.setattr(GitRunner, "run", ran)
    return used


def test_one_commit(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n", "Add a\n\nBecause it was needed.")
    [found] = choose(repo.path, [sha])
    assert found.sha == sha
    assert (found.reading, found.reachability, found.gap) == (FOUND, Reachability.REACHABLE, None)
    assert message(found) == "Add a\n\nBecause it was needed.\n"
    assert found.text is not None
    assert found.text.author.raw.name == "Test Author"
    assert int(found.text.author.when.timestamp()) == 1_700_000_060


def test_text_equals_the_commit_stream(repo: TestRepo) -> None:
    build_source(repo)
    repo.write(".mailmap", "Mapped Name <mapped@example.com> <author@example.com>\n")
    repo.commit("map names")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with reader.commits(snapshot) as stream:
        expected = {commit.sha: (commit.author, commit.message) for commit in stream}
    found = reader.chosen_commits(snapshot, list(expected), seconds=SECONDS)
    assert len(found) == len(expected) > 8
    for commit in found:
        assert commit.text is not None
        assert (commit.text.author, commit.text.message) == expected[commit.sha]
    assert found[0].text is not None and found[0].text.author.mapped.name == "Mapped Name"


def test_requested_order_is_kept_for_root_and_merge(repo: TestRepo) -> None:
    named = build_source(repo)
    wanted = [named["m"], named["c1"], named["s2"], named["c3"]]
    found = choose(repo.path, wanted)
    assert [commit.sha for commit in found] == wanted
    assert [message(commit).strip() for commit in found] == [
        "merge",
        "first",
        "side two",
        "exact rename",
    ]


def test_an_empty_request_reads_nothing(repo: TestRepo, commands: list[str]) -> None:
    repo.commit_file("a", "a\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    commands.clear()
    assert reader.chosen_commits(snapshot, [], seconds=SECONDS) == ()
    assert not {"log_commits", "cat_file_batch_check", "rev_list"} & set(commands)


@pytest.mark.parametrize(("count", "batches"), [(3, 1), (4, 2), (6, 2), (7, 3)])
def test_batches(
    repo: TestRepo,
    monkeypatch: pytest.MonkeyPatch,
    commands: list[str],
    count: int,
    batches: int,
) -> None:
    monkeypatch.setattr(_chosen_commits, "BATCH_COMMITS", 3)
    commits = history(repo, count)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    commands.clear()
    found = reader.chosen_commits(snapshot, commits, seconds=SECONDS)
    assert [message(commit).strip() for commit in found] == [f"change {n}" for n in range(count)]
    assert commands.count("log_commits") == batches
    assert commands.count("rev_list") == 1


def test_a_repeated_commit_is_read_once(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_chosen_commits, "BATCH_COMMITS", 2)
    asked: list[str] = []
    log = _chosen_commits._Reading._log

    def recorded(self: Any, ids: list[str]) -> ReaderError | None:
        asked.extend(ids)
        return log(self, ids)

    monkeypatch.setattr(_chosen_commits._Reading, "_log", recorded)
    a, b, c = history(repo, 3)
    found = choose(repo.path, [b, b, a, ABSENT, c, a, b, ABSENT])
    assert [commit.sha for commit in found] == [b, a, ABSENT, c]
    assert asked == [b, a, c]


@pytest.mark.parametrize("position", [0, 2, 4])
def test_a_missing_commit_affects_only_itself(repo: TestRepo, position: int) -> None:
    commits = history(repo, 4)
    commits.insert(position, ABSENT)
    found = choose(repo.path, commits)
    assert [commit.sha for commit in found] == commits
    assert [commit.sha for commit in found if commit.reading is MISSING] == [ABSENT]
    assert readings(found).count(FOUND) == 4
    assert found[position].text is None and found[position].reachability is None


def test_every_commit_missing(repo: TestRepo) -> None:
    repo.commit_file("a", "a\n")
    found = choose(repo.path, [ABSENT, "2" * 40])
    assert readings(found) == [MISSING, MISSING]


def test_other_objects_are_the_wrong_type(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n")
    repo.git("tag", "-a", "v1", "-m", "release")
    others = [repo.rev("HEAD^{tree}"), repo.rev("HEAD:a"), repo.rev("v1")]
    found = choose(repo.path, [*others, sha])
    assert readings(found) == [CommitReading.WRONG_TYPE] * 3 + [FOUND]


def broken_content(repo: TestRepo, sha: str, kind: str) -> bytes:
    if kind == "garbage":
        return b"not a git object"
    if kind == "empty":
        return b""
    return (repo.path / ".git" / "objects" / sha[:2] / sha[2:]).read_bytes()[:60]


@pytest.mark.parametrize("position", [0, 4, 8])
@pytest.mark.parametrize("kind", ["garbage", "empty", "cut"])
def test_a_damaged_commit_is_unreadable_not_missing(
    repo: TestRepo, kind: str, position: int
) -> None:
    commits = history(repo, 9)
    side = repo.git("commit-tree", "HEAD^{tree}", "-m", "alone")
    commits[position] = side
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    damage(repo, side, broken_content(repo, side, kind))
    found = reader.chosen_commits(snapshot, commits, seconds=SECONDS)
    assert [commit.sha for commit in found if commit.reading is not FOUND] == [side]
    broken = found[position]
    assert broken.reading is UNREADABLE
    assert broken.gap is not None
    assert broken.gap.cause is GapCause.DAMAGED_OBJECT and broken.gap.object_ids == (side,)


def test_a_damaged_commit_costs_few_commands(repo: TestRepo, commands: list[str]) -> None:
    commits = history(repo, 40)
    side = repo.git("commit-tree", "HEAD^{tree}", "-m", "alone")
    commits.insert(17, side)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    damage(repo, side, broken_content(repo, side, "cut"))
    commands.clear()
    found = reader.chosen_commits(snapshot, commits, seconds=SECONDS)
    assert readings(found).count(FOUND) == 40
    assert commands.count("log_commits") <= 14


def test_several_kinds_of_failure_together(repo: TestRepo) -> None:
    commits = history(repo, 6)
    first = repo.git("commit-tree", "HEAD^{tree}", "-m", "one")
    second = repo.git("commit-tree", "HEAD^{tree}", "-m", "two")
    wanted = [first, commits[0], ABSENT, commits[1], repo.rev("HEAD:a"), second, *commits[2:]]
    damage(repo, first, broken_content(repo, first, "cut"))
    damage(repo, second, b"")
    found = choose(repo.path, wanted)
    assert [commit.sha for commit in found] == wanted
    assert readings(found) == [
        UNREADABLE,
        FOUND,
        MISSING,
        FOUND,
        CommitReading.WRONG_TYPE,
        UNREADABLE,
        *[FOUND] * 4,
    ]


@pytest.mark.parametrize("bad", ["", "HEAD", "--all", "1" * 39, "1" * 41, "G" * 40, "A" * 40])
def test_malformed_ids_are_refused(repo: TestRepo, bad: str) -> None:
    sha = repo.commit_file("a", "a\n")
    with pytest.raises(RequestError):
        choose(repo.path, [sha, bad])


def test_a_single_text_is_not_a_list_of_commits(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n")
    with pytest.raises(RequestError):
        choose(repo.path, sha)


@pytest.mark.parametrize("seconds", [-1.0, math.nan])
def test_bad_time_is_refused(repo: TestRepo, seconds: float) -> None:
    sha = repo.commit_file("a", "a\n")
    with pytest.raises(RequestError):
        choose(repo.path, [sha], seconds)


def test_sha256(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo(object_format="sha256")
    sha = repo.commit_file("a", "a\n", "long id")
    found = choose(repo.path, ["2" * 64, sha])
    assert readings(found) == [MISSING, FOUND]
    assert message(found[1]) == "long id\n"
    with pytest.raises(RequestError):
        choose(repo.path, [ABSENT])


@pytest.mark.parametrize("kind", ["blobless", "treeless"])
def test_partial_clones(repo: TestRepo, tmp_path: Path, kind: str) -> None:
    build_source(repo)
    copy = clone(repo, tmp_path / "copy", *KINDS[kind][0])
    commits = copy.git("rev-list", "--all").split()
    found = choose(copy.path, [*commits, ABSENT])
    assert readings(found) == [FOUND] * len(commits) + [UNREADABLE]
    assert {c.reachability for c in found[:-1]} == {Reachability.REACHABLE}
    gap = found[-1].gap
    assert gap is not None and gap.cause is GapCause.MISSING_OBJECT


def test_shallow_clone(repo: TestRepo, tmp_path: Path) -> None:
    named = build_source(repo)
    copy = clone(repo, tmp_path / "copy", *KINDS["shallow"][0])
    commits = copy.git("rev-list", "--all").split()
    found = choose(copy.path, [*commits, named["c1"]])
    assert readings(found) == [FOUND] * len(commits) + [MISSING]
    assert {c.reachability for c in found[:-1]} == {Reachability.REACHABLE}
    alone = copy.git("commit-tree", "HEAD^{tree}", "-m", "alone")
    assert choose(copy.path, [alone])[0].reachability is Reachability.UNKNOWN


def reached(repo: TestRepo, *commits: str) -> list[Reachability | None]:
    return [commit.reachability for commit in choose(repo.path, commits)]


def test_unreachable_after_a_reset(repo: TestRepo) -> None:
    kept, first, second = history(repo, 3)
    repo.git("reset", "-q", "--hard", kept)
    assert reached(repo, second, kept, first) == [
        Reachability.UNREACHABLE,
        Reachability.REACHABLE,
        Reachability.UNREACHABLE,
    ]


@pytest.mark.parametrize("options", [["v1"], ["-a", "v1", "-m", "release"]])
def test_a_tag_alone_keeps_a_commit_reachable(repo: TestRepo, options: list[str]) -> None:
    kept, tagged = history(repo, 2)
    repo.git("tag", *options)
    repo.git("reset", "-q", "--hard", kept)
    assert reached(repo, tagged) == [Reachability.REACHABLE]


def test_a_detached_head_keeps_a_commit_reachable(repo: TestRepo) -> None:
    repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "--detach")
    sha = repo.commit_file("a", "b\n")
    assert reached(repo, sha) == [Reachability.REACHABLE]


def test_no_branch_or_tag_at_all(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n")
    repo.git("update-ref", "-d", "refs/heads/main")
    assert reached(repo, sha) == [Reachability.UNREACHABLE]


def test_a_failed_reachability_command_keeps_the_commits(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = repo.commit_file("a", "a\n")
    monkeypatch.setattr(_chosen_commits, "_outside", lambda *_: None)
    [found] = choose(repo.path, [sha])
    assert (found.reading, found.reachability) == (FOUND, Reachability.UNKNOWN)


def test_damaged_history_leaves_reachability_unknown(repo: TestRepo) -> None:
    root, middle, _ = history(repo, 3)
    alone = repo.git("commit-tree", "HEAD^{tree}", "-p", middle, "-m", "alone")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    damage(repo, middle, b"")
    found = reader.chosen_commits(snapshot, [root, alone], seconds=SECONDS)
    assert readings(found) == [FOUND, FOUND]
    assert found[1].reachability is Reachability.UNKNOWN


def test_an_empty_message(repo: TestRepo) -> None:
    tree = repo.git("hash-object", "-t", "tree", "-w", "/dev/null")
    empty = repo.git("commit-tree", tree, input="")
    other = repo.git("commit-tree", tree, "-m", "after")
    assert [message(commit) for commit in choose(repo.path, [empty, other])] == ["", "after\n"]


def test_an_oversized_message_is_cut_and_marked(repo: TestRepo) -> None:
    large = repo.commit_file("a", "a\n", "x" * 500)
    small = repo.commit_file("a", "b\n", "small")
    reader = LocalGitReader(repo.path, limits=Limits(message_bytes=100))
    found = choose(reader, [large, small])
    assert message(found[0]) == "x" * 100
    assert found[0].text is not None and found[0].text.message.truncated
    assert message(found[1]) == "small\n"


def test_text_that_is_not_utf8(repo: TestRepo) -> None:
    header, _, _ = repo.git_bytes("cat-file", "commit", history(repo, 1)[0]).partition(b"\n\n")
    content = header + b"\n\ncaf\xe9 \xff\n"
    sha = repo.git_bytes("hash-object", "-t", "commit", "-w", "--stdin", input=content).decode()
    [found] = choose(repo.path, [sha.strip()])
    assert found.text is not None and found.text.message.altered
    assert "\ufffd" in message(found)


@pytest.mark.parametrize("chunk", [1, 41])
def test_chunk_boundaries_do_not_matter(repo: TestRepo, chunk: int) -> None:
    kept, *lost = history(repo, 4)
    repo.git("reset", "-q", "--hard", kept)
    reader = LocalGitReader(repo.path, limits=Limits(read_chunk_bytes=chunk))
    assert choose(reader, [kept, *lost]) == choose(repo.path, [kept, *lost])


def test_no_time_left_starts_no_git_command(repo: TestRepo, commands: list[str]) -> None:
    commits = history(repo, 3)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    ran = len(commands)
    found = reader.chosen_commits(snapshot, commits, seconds=0)
    assert readings(found) == [UNREADABLE] * 3
    for commit in found:
        assert commit.gap is not None and commit.gap.limit is not None
        assert commit.gap.cause is GapCause.LIMIT_REACHED
        assert commit.gap.limit.kind is LimitKind.BULK_TIME
    assert "log_commits" not in commands[ran:]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(local, "Deadline", lambda seconds: Deadline(seconds, clock=clock))
    return clock


def test_time_running_out_between_batches_keeps_what_was_read(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    monkeypatch.setattr(_chosen_commits, "BATCH_COMMITS", 2)
    log = _chosen_commits._Reading._log

    def slow(self: Any, ids: list[str]) -> ReaderError | None:
        result = log(self, ids)
        clock.now += 20
        return result

    monkeypatch.setattr(_chosen_commits._Reading, "_log", slow)
    found = choose(repo.path, history(repo, 6))
    assert readings(found) == [FOUND] * 4 + [UNREADABLE] * 2
    assert {commit.reachability for commit in found[:4]} == {Reachability.UNKNOWN}


def test_time_running_out_while_isolating_a_failure(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    commits = history(repo, 4)
    side = repo.git("commit-tree", "HEAD^{tree}", "-m", "alone")
    damage(repo, side, broken_content(repo, side, "cut"))
    log = _chosen_commits._Reading._log

    def slow(self: Any, ids: list[str]) -> ReaderError | None:
        result = log(self, ids)
        clock.now = SECONDS
        return result

    monkeypatch.setattr(_chosen_commits._Reading, "_log", slow)
    found = choose(repo.path, [*commits, side])
    assert readings(found) == [UNREADABLE] * 5
    assert {commit.gap.cause for commit in found if commit.gap} == {GapCause.LIMIT_REACHED}


def test_a_slow_git_command_is_stopped(repo: TestRepo, tmp_path: Path) -> None:
    sha = repo.commit_file("a", "a\n")
    script = tmp_path / "git"
    script.write_text(
        '#!/bin/sh\nfor item in "$@"; do\n'
        '  [ "$item" = "--no-walk=unsorted" ] && exec sleep 20\ndone\n'
        'exec /usr/bin/git "$@"\n'
    )
    script.chmod(0o755)
    reader = LocalGitReader(repo.path, git_path=script)
    [found] = choose(reader, [sha], seconds=1.5)
    assert found.reading is UNREADABLE
    assert found.gap is not None and found.gap.cause is GapCause.LIMIT_REACHED


def test_a_reader_with_no_free_process_is_busy(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n")
    reader = LocalGitReader(repo.path, limits=Limits(git_processes=1, busy_wait_seconds=0.1))
    snapshot = reader.snapshot()
    with reader.commits(snapshot), pytest.raises(BusyError):
        reader.chosen_commits(snapshot, [sha], seconds=SECONDS)


def test_a_repository_that_disappears_stops_the_operation(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = history(repo, 3)
    log = _chosen_commits._Reading._log

    def gone(self: Any, ids: list[str]) -> ReaderError | None:
        shutil.rmtree(repo.path / ".git", ignore_errors=True)
        return log(self, ids)

    monkeypatch.setattr(_chosen_commits._Reading, "_log", gone)
    with pytest.raises((RepositoryError, RepositoryChangedError)):
        choose(repo.path, commits)


def test_a_result_must_be_consistent(repo: TestRepo) -> None:
    [found] = choose(repo.path, [repo.commit_file("a", "a\n")])
    with pytest.raises(ValueError, match="exactly when"):
        ChosenCommit(ABSENT, FOUND)
    with pytest.raises(ValueError, match="exactly when"):
        ChosenCommit(ABSENT, MISSING, found.text, Reachability.REACHABLE)
    [late] = choose(repo.path, [found.sha], seconds=0)
    with pytest.raises(ValueError, match="only an unreadable"):
        ChosenCommit(ABSENT, MISSING, gap=late.gap)
