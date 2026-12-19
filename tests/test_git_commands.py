from __future__ import annotations

import dataclasses
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import ObjectFormat
from git_repository_historian.reader import _git_commands
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.git import (
    ALLOWED_SUBCOMMANDS,
    TEMPLATES,
    BlameMode,
    GitCommand,
    GitExecutable,
    GitRunner,
    LogChanges,
    ObjectKind,
    PatchIdMode,
    RenameMode,
    RevParseQuery,
    batch_object_records,
    batch_path_records,
    cmd_blame,
    cmd_cat_file_batch,
    cmd_cat_file_batch_check,
    cmd_cat_file_object,
    cmd_config_list_file,
    cmd_diff_tree_candidate,
    cmd_diff_tree_changes,
    cmd_diff_tree_patch,
    cmd_diff_tree_patches_stdin,
    cmd_log_commits,
    cmd_log_file_history,
    cmd_log_line_history,
    cmd_ls_tree_entry,
    cmd_ls_tree_paths,
    cmd_merge_base_all,
    cmd_merge_base_is_ancestor,
    cmd_patch_id,
    cmd_reflog_latest,
    cmd_resolve_commit,
    cmd_resolve_ref,
    cmd_rev_list,
    cmd_rev_list_left_right_count,
    cmd_rev_list_missing,
    cmd_rev_parse_query,
    cmd_snapshot_refs,
    cmd_symbolic_ref_head,
    cmd_version,
    find_git,
    object_id_lines,
    revision_lines,
)
from git_repository_historian.reader.limits import Limits
from tests.conftest import TestRepo

SHA1 = ObjectFormat.SHA1


@pytest.fixture
def runner(repo: TestRepo) -> GitRunner:
    return GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())


def run_ok(runner: GitRunner, command: GitCommand, stdin: bytes | None = None) -> bytes:
    result = runner.run(command, operation="test", stdin=stdin)
    assert result.returncode == 0, result.stderr
    return result.stdout


def recording_git(tmp_path: Path) -> tuple[GitExecutable, Path]:
    marker = tmp_path / "started"
    script = tmp_path / "fake-git"
    script.write_text(f"#!/bin/sh\n/usr/bin/touch {marker}\n")
    script.chmod(0o700)
    return GitExecutable(script, (2, 56, 1)), marker


def test_allowlist_is_exact() -> None:
    assert (
        frozenset(
            {
                "version",
                "rev-parse",
                "symbolic-ref",
                "for-each-ref",
                "rev-list",
                "merge-base",
                "log",
                "diff-tree",
                "patch-id",
                "blame",
                "ls-tree",
                "cat-file",
                "config",
            }
        )
        == ALLOWED_SUBCOMMANDS
    )


@pytest.mark.parametrize("name", ["reflog", "diff", "show", "gc", "evil-alias", "-c", ""])
def test_unlisted_subcommand_refused_at_construction(name: str) -> None:
    with pytest.raises(RequestError):
        _git_commands._command("x", name, ())


def test_command_cannot_be_built_outside_templates() -> None:
    with pytest.raises(TypeError):
        GitCommand(name="x", subcommand="log", args=())


def test_unlisted_subcommand_refused_before_process_starts(tmp_path: Path, repo: TestRepo) -> None:
    git, marker = recording_git(tmp_path)
    runner = GitRunner(git, repo.path / ".git", limits=Limits(), safe_directories=())
    tampered = cmd_snapshot_refs()
    object.__setattr__(tampered, "subcommand", "reflog")
    with pytest.raises(RequestError):
        runner.run(tampered, operation="t")
    writer = cmd_symbolic_ref_head()
    object.__setattr__(writer, "args", ("HEAD", "refs/heads/x"))
    with pytest.raises(RequestError):
        runner.run(writer, operation="t")
    with pytest.raises(RequestError):
        runner.run(cmd_config_list_file(tmp_path / "c"), operation="t")
    with pytest.raises(RequestError):
        runner.run(cmd_version(), operation="t")
    forged = dataclasses.replace(cmd_snapshot_refs())
    object.__setattr__(forged, "key", None)
    with pytest.raises(RequestError):
        runner.run(forged, operation="t")
    assert not marker.exists()
    assert runner.free_slots == 2


def test_repository_alias_never_runs(repo: TestRepo, runner: GitRunner, tmp_path: Path) -> None:
    marker = tmp_path / "alias-ran"
    repo.git("config", "alias.log", f"!/usr/bin/touch {marker}")
    repo.git("config", "alias.evil", f"!/usr/bin/touch {marker}")
    repo.commit_file("a", "a\n")
    head = repo.rev()
    with runner.stream(
        cmd_log_commits(), operation="t", stdin=[revision_lines([head], SHA1)]
    ) as stream:
        assert b"".join(stream)
    assert not marker.exists()


def test_every_template_is_listed() -> None:
    names = {name for name in dir(_git_commands) if name.startswith("cmd_")}
    assert names == {template.__name__ for template in TEMPLATES}


@pytest.mark.parametrize(
    "build",
    [
        lambda: cmd_resolve_commit("--all"),
        lambda: cmd_resolve_commit("--output=FILE"),
        lambda: cmd_resolve_commit("^HEAD"),
        lambda: cmd_resolve_commit(":/x"),
        lambda: cmd_resolve_commit("a^{/x}"),
        lambda: cmd_resolve_commit("HEAD\nmain"),
        lambda: cmd_resolve_commit(""),
        lambda: cmd_resolve_ref("main"),
        lambda: cmd_resolve_ref("--all"),
        lambda: cmd_reflog_latest("--all"),
        lambda: cmd_ls_tree_paths("--all"),
        lambda: cmd_ls_tree_paths("HEAD"),
        lambda: cmd_ls_tree_entry("--all", "a"),
        lambda: cmd_ls_tree_entry("a" * 40, "../a"),
        lambda: cmd_ls_tree_entry("a" * 40, "/abs"),
        lambda: cmd_ls_tree_entry("a" * 40, "a\0b"),
        lambda: cmd_diff_tree_patch("a" * 40, "HEAD"),
        lambda: cmd_diff_tree_patch("a" * 40, paths=["../x"]),
        lambda: cmd_diff_tree_patch("a" * 40, paths="abc"),
        lambda: cmd_blame("a" * 40, "f", ignore_revs=["HEAD"]),
        lambda: cmd_blame("a" * 40, "f", ignore_revs="a" * 40),
        lambda: cmd_blame("a" * 40, "f", line_range=(0, 3)),
        lambda: cmd_blame("a" * 40, "f", line_range=(5, 3)),
        lambda: cmd_log_line_history("a" * 40, "f", 3, 1),
        lambda: cmd_log_line_history("a" * 40, "f", True, 2),
        lambda: cmd_merge_base_all("--all", "a" * 40),
        lambda: cmd_merge_base_is_ancestor("a" * 40, "^" + "a" * 39),
        lambda: cmd_rev_list_left_right_count("a" * 40, "HEAD"),
        lambda: cmd_cat_file_object(ObjectKind.BLOB, "HEAD:a"),
        lambda: cmd_diff_tree_candidate("a" * 40, "b" * 40, "a", "/etc/passwd"),
        lambda: cmd_log_file_history("main"),
        lambda: cmd_config_list_file(Path("relative")),
        cmd_rev_parse_query,
    ],
)
def test_templates_refuse_bad_values(build: Callable[[], GitCommand]) -> None:
    with pytest.raises(RequestError):
        build()


@pytest.mark.parametrize(
    ("command", "stdin"),
    [
        (cmd_rev_list(), b"--all\n"),
        (cmd_rev_list(), b"HEAD\n"),
        (cmd_rev_list(), b"a" * 40 + b"\n--all\n"),
        (cmd_rev_list(), b"a" * 40),
        (cmd_rev_list_missing(), b"^^" + b"a" * 40 + b"\n"),
        (cmd_log_commits(), b"--output=/tmp/x\n"),
        (cmd_cat_file_batch(), b"HEAD\0"),
        (cmd_cat_file_batch_check(), b"a" * 40 + b":../x\0"),
        (cmd_diff_tree_patches_stdin(), b"a" * 40 + b" --all\n"),
    ],
)
def test_stdin_lines_checked_before_start(
    tmp_path: Path, repo: TestRepo, command: GitCommand, stdin: bytes
) -> None:
    git, marker = recording_git(tmp_path)
    runner = GitRunner(git, repo.path / ".git", limits=Limits(), safe_directories=())
    with pytest.raises(RequestError):
        runner.run(command, operation="t", stdin=stdin)
    assert not marker.exists()


def test_stdin_must_match_template(runner: GitRunner) -> None:
    with pytest.raises(RequestError):
        runner.run(cmd_rev_list(), operation="t")
    with pytest.raises(RequestError):
        runner.run(cmd_snapshot_refs(), operation="t", stdin=b"")
    with pytest.raises(RequestError):
        runner.pipeline(cmd_diff_tree_patches_stdin(), cmd_rev_list(), operation="t", stdin=b"")


def test_input_builders_check_ids() -> None:
    head = "a" * 40
    assert revision_lines([head], SHA1, exclude=[head]) == f"{head}\n^{head}\n".encode()
    assert object_id_lines([head], SHA1) == f"{head}\n".encode()
    assert batch_object_records([head], SHA1) == f"{head}\0".encode()
    assert batch_path_records([(head, "a\nb")], SHA1) == f"{head}:a\nb\0".encode()
    with pytest.raises(RequestError):
        revision_lines(["--all"], SHA1)
    with pytest.raises(RequestError):
        object_id_lines(["b" * 64], SHA1)
    with pytest.raises(RequestError):
        batch_path_records([(head, "../x")], SHA1)


def test_snapshot_and_resolution(repo: TestRepo, runner: GitRunner) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.git("tag", "v1")
    repo.git("update-ref", "refs/heads/--all", first)
    second = repo.commit_file("a.txt", "b\n")
    refs = run_ok(runner, cmd_snapshot_refs()).decode()
    assert f"HEAD\0{second}\0refs/heads/main" in refs
    assert f"refs/heads/--all\0{first}\0" in refs
    assert f"refs/tags/v1\0{first}\0" in refs
    assert run_ok(runner, cmd_resolve_commit("HEAD")).strip().decode() == second
    assert run_ok(runner, cmd_resolve_commit("refs/heads/--all")).strip().decode() == first
    assert run_ok(runner, cmd_resolve_commit("HEAD~1")).strip().decode() == first
    assert run_ok(runner, cmd_resolve_ref("refs/heads/--all")).strip().decode() == first
    missing = runner.run(cmd_resolve_commit("nothing"), operation="t")
    assert missing.returncode != 0
    assert missing.stdout == b""
    assert run_ok(runner, cmd_symbolic_ref_head()) == b"refs/heads/main\n"
    query = cmd_rev_parse_query(RevParseQuery.OBJECT_FORMAT, RevParseQuery.IS_SHALLOW)
    assert run_ok(runner, query) == b"sha1\nfalse\n"


def test_symbolic_ref_on_empty_repository(runner: GitRunner) -> None:
    assert run_ok(runner, cmd_symbolic_ref_head()) == b"refs/heads/main\n"
    assert runner.run(cmd_snapshot_refs(), operation="t").returncode == 0


def test_cat_file_batches(repo: TestRepo, runner: GitRunner) -> None:
    head = repo.commit_file("dir/na\nme", "content\n")
    check = run_ok(
        runner,
        cmd_cat_file_batch_check(),
        batch_object_records([head, "f" * 40], SHA1)
        + batch_path_records([(head, "dir/na\nme")], SHA1),
    )
    records = check.split(b"\0")
    assert records[0] == f"{head} commit".encode() + records[0][47:]
    assert records[1] == b"f" * 40 + b" missing"
    assert records[2].endswith(b" blob 8")
    content = run_ok(runner, cmd_cat_file_batch(), batch_path_records([(head, "dir/na\nme")], SHA1))
    assert content.endswith(b" blob 8\0content\n\0")
    raw = run_ok(runner, cmd_cat_file_object(ObjectKind.COMMIT, head))
    assert raw.startswith(b"tree ")


def test_large_stdin_does_not_deadlock(repo: TestRepo, runner: GitRunner) -> None:
    head = repo.commit_file("a", "a\n")
    stdin = batch_object_records([head] * 20_000, SHA1)
    out = run_ok(runner, cmd_cat_file_batch_check(), stdin)
    assert out.count(b"\0") == 20_000


def test_log_and_rev_list_templates(repo: TestRepo, runner: GitRunner) -> None:
    root = repo.commit_file("a.txt", "one\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b.txt", "side\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("a.txt", "two\n")
    merge = repo.merge("side")
    for changes in LogChanges:
        for walk in (True, False):
            with runner.stream(
                cmd_log_commits(changes, walk=walk),
                operation="t",
                stdin=[revision_lines([merge], SHA1)],
            ) as stream:
                data = b"".join(stream)
            assert stream.returncode == 0
            assert data.count(b"\x1e") == (4 if walk else 1)
    with runner.stream(
        cmd_log_commits(), operation="t", stdin=[revision_lines([merge], SHA1, exclude=[side])]
    ) as stream:
        assert b"".join(stream).count(b"\x1e") == 2
    listed = run_ok(runner, cmd_rev_list(), revision_lines([merge], SHA1, exclude=[main]))
    assert set(listed.split()) == {merge.encode(), side.encode()}
    missing = run_ok(runner, cmd_rev_list_missing(), revision_lines([merge], SHA1))
    assert len(missing.split()) == 4
    assert run_ok(runner, cmd_rev_list_left_right_count(side, main)) == b"1\t1\n"
    assert run_ok(runner, cmd_merge_base_all(side, main)).strip().decode() == root
    assert runner.run(cmd_merge_base_is_ancestor(root, merge), operation="t").returncode == 0
    assert runner.run(cmd_merge_base_is_ancestor(side, main), operation="t").returncode == 1
    history = run_ok(runner, cmd_log_file_history(merge))
    assert history.count(b"\x1e") == 5
    exact = run_ok(runner, cmd_log_file_history(merge, renames=RenameMode.EXACT))
    assert exact.count(b"\x1e") == 5
    assert "-M100%" in cmd_log_file_history(merge, renames=RenameMode.EXACT).args
    reflog = run_ok(runner, cmd_reflog_latest("refs/heads/main"))
    assert reflog.startswith(merge.encode() + b"\0main@{")


def test_diff_and_patch_templates(repo: TestRepo, runner: GitRunner) -> None:
    root = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("move")
    changes = run_ok(runner, cmd_diff_tree_changes(moved, root))
    assert b"R100\0a.txt\0b.txt\0" in changes
    off = run_ok(runner, cmd_diff_tree_changes(moved, root, renames=RenameMode.OFF))
    assert b"D\0a.txt\0" in off and b"A\0b.txt\0" in off
    counts = run_ok(runner, cmd_diff_tree_changes(root, line_counts=True))
    assert b"3\t0\ta.txt\0" in counts
    patch = run_ok(runner, cmd_diff_tree_patch(root))
    assert b"+++ b/a.txt" in patch
    limited = run_ok(
        runner, cmd_diff_tree_patch(moved, root, paths=["b.txt"], renames=RenameMode.OFF)
    )
    assert b"b/b.txt" in limited and b"a/a.txt" not in limited
    candidate = run_ok(runner, cmd_diff_tree_candidate(root, moved, "a.txt", "b.txt"))
    assert b"a.txt\0b.txt\0" in candidate
    for mode in PatchIdMode:
        first, second = runner.pipeline(
            cmd_diff_tree_patches_stdin(),
            cmd_patch_id(mode),
            operation="t",
            stdin=object_id_lines([root, moved], SHA1),
        )
        assert first.returncode == 0 and second.returncode == 0
        assert first.stdout == b""
        lines = second.stdout.split(b"\n")
        assert {line.split()[1] for line in lines if line} == {root.encode(), moved.encode()}
    assert runner.free_slots == 2


def test_paths_are_literal(repo: TestRepo, runner: GitRunner) -> None:
    head = repo.commit_file("a.txt", "a\n")
    repo.commit_file("--output=x", "o\n")
    repo.commit_file(":(top)a", "t\n")
    last = repo.rev()
    assert run_ok(runner, cmd_diff_tree_patch(head, paths=["*.txt"])) == b""
    assert run_ok(runner, cmd_ls_tree_entry(last, "*.txt")) == b""
    entry = run_ok(runner, cmd_ls_tree_entry(last, "--output=x"))
    assert entry.endswith(b"\t--output=x\0")
    assert run_ok(runner, cmd_ls_tree_entry(last, ":(top)a")).endswith(b"\t:(top)a\0")
    assert not (repo.path / ".git" / "x").exists()


def test_blame_and_line_history(repo: TestRepo, runner: GitRunner) -> None:
    first = repo.commit_file("f:x", "a\nb\nc\n")
    second = repo.commit_file("f:x", "a\nB\nc\n")
    repo.write(".git-blame-ignore-revs", second + "\n")
    repo.git("config", "blame.ignoreRevsFile", ".git-blame-ignore-revs")
    third = repo.commit("add ignore file")
    for mode in BlameMode:
        out = run_ok(runner, cmd_blame(third, "f:x", mode=mode))
        assert out.count(second.encode()) >= 1
    ignored = run_ok(runner, cmd_blame(third, "f:x", ignore_revs=[second], line_range=(2, 2)))
    assert ignored.startswith(first.encode())
    assert b"ignored" in ignored or b"unblamable" in ignored
    lines = run_ok(runner, cmd_log_line_history(third, "f:x", 2, 2))
    assert lines.count(b"\x1e") == 2
    entry = run_ok(runner, cmd_ls_tree_entry(third, "f:x"))
    assert entry.startswith(b"100644 blob ")


def test_repository_settings_run_no_program(
    repo: TestRepo, runner: GitRunner, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    evil = tmp_path / "evil"
    evil.write_text(f'#!/bin/sh\n/usr/bin/touch {marker}\n/usr/bin/cat "$1" 2>/dev/null\nexit 0\n')
    evil.chmod(0o700)
    repo.commit_file("f.txt", "one\n")
    for key, value in (
        ("core.pager", str(evil)),
        ("pager.log", str(evil)),
        ("diff.external", str(evil)),
        ("core.fsmonitor", str(evil)),
        ("diff.evil.textconv", str(evil)),
        ("diff.evil.command", str(evil)),
        ("blame.ignoreRevsFile", ""),
        ("log.showSignature", "true"),
        ("gpg.program", str(evil)),
        ("core.hooksPath", str(tmp_path)),
        ("color.ui", "always"),
        ("diff.noprefix", "true"),
        ("core.commitGraph", "true"),
    ):
        repo.git("config", key, value)
    (repo.path / ".git" / "info").mkdir(exist_ok=True)
    (repo.path / ".git" / "info" / "attributes").write_text("* diff=evil\n")
    (repo.path / ".gitattributes").write_text("* diff=evil\n")
    head = repo.commit_file("f.txt", "two\n")
    control = subprocess.run(
        ["/usr/bin/git", "log", "-p", "-1"],
        cwd=repo.path,
        env=repo.env,
        capture_output=True,
        check=False,
    )
    assert control.returncode == 0
    assert marker.exists()
    marker.unlink()
    patch = run_ok(runner, cmd_diff_tree_patch(head))
    assert b"-one\n+two\n" in patch
    assert b"\x1b[" not in patch
    assert b"--- a/f.txt" in patch
    with runner.stream(
        cmd_log_commits(), operation="t", stdin=[revision_lines([head], SHA1)]
    ) as stream:
        b"".join(stream)
    run_ok(runner, cmd_blame(head, "f.txt"))
    run_ok(runner, cmd_blame(head, "f.txt", mode=BlameMode.SEMANTIC))
    run_ok(runner, cmd_log_line_history(head, "f.txt", 1, 1))
    run_ok(runner, cmd_log_file_history(head))
    run_ok(runner, cmd_cat_file_batch(), batch_path_records([(head, "f.txt")], SHA1))
    runner.pipeline(
        cmd_diff_tree_patches_stdin(),
        cmd_patch_id(PatchIdMode.STABLE),
        operation="t",
        stdin=object_id_lines([head], SHA1),
    )
    assert not marker.exists()
