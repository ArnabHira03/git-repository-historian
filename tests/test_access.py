from __future__ import annotations

import os
import socket
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.reader.access import (
    AccessReport,
    ConfigReader,
    ReferenceKind,
    check_access,
)
from git_repository_historian.reader.errors import AccessRefusedError, NotARepositoryError
from git_repository_historian.reader.limits import Limits
from tests.conftest import GIT, TestRepo

LIMITS = Limits()


class RecordingReader:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = dict(env, GIT_DIR=os.devnull)
        self.calls: list[Path] = []

    def __call__(self, path: Path) -> list[tuple[str, bytes]]:
        self.calls.append(path)
        result = subprocess.run(
            [GIT, "config", "--file", str(path), "--no-includes", "--list", "-z"],
            env=self.env,
            cwd="/",
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("git config failed")
        pairs: list[tuple[str, bytes]] = []
        for record in result.stdout.split(b"\0"):
            if not record:
                continue
            key, _, value = record.partition(b"\n")
            pairs.append((key.decode(), value))
        return pairs


@pytest.fixture
def reader(git_env: dict[str, str]) -> RecordingReader:
    return RecordingReader(git_env)


def committed(make_repo: Callable[..., TestRepo], name: str = "repo") -> TestRepo:
    repo = make_repo(name)
    repo.commit_file("a.txt", "a\n")
    return repo


def refused(
    top: Path, reader: ConfigReader, allowed: list[Path] | None = None
) -> list[tuple[str, str, str]]:
    with pytest.raises(AccessRefusedError) as info:
        check_access(top, allowed or [], reader, limits=LIMITS)
    return [(r.kind, r.source, r.destination) for r in info.value.references]


def accepted(top: Path, reader: ConfigReader, allowed: list[Path] | None = None) -> AccessReport:
    return check_access(top, allowed or [], reader, limits=LIMITS)


def kinds(found: list[tuple[str, str, str]]) -> set[str]:
    return {item[0] for item in found}


def destinations(found: list[tuple[str, str, str]]) -> set[str]:
    return {item[2] for item in found}


def add_config(repo: TestRepo, key: str, value: str, file: Path | None = None) -> None:
    target = file or repo.path / ".git" / "config"
    subprocess.run(
        [GIT, "config", "--file", str(target), "--add", key, value],
        env=repo.env,
        check=True,
        capture_output=True,
    )


def outside(tmp_path: Path, name: str = "outside") -> Path:
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder.resolve()


def test_plain_repository_accepted(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    report = accepted(repo.path, reader)
    real = repo.path.resolve()
    assert report.top == real
    assert report.git_dir == real / ".git"
    assert report.common_dir == real / ".git"
    assert report.object_dirs == (real / ".git" / "objects",)
    assert report.config_files == (real / ".git" / "config",)


def test_bare_repository_named_directly(
    make_repo: Callable[..., TestRepo], reader: RecordingReader
):
    repo = make_repo("bare.git", bare=True)
    report = accepted(repo.path, reader)
    assert report.git_dir == repo.path.resolve()
    assert report.common_dir == repo.path.resolve()


def test_subfolder_refused(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    (repo.path / "sub").mkdir()
    with pytest.raises(NotARepositoryError, match="inside a repository"):
        accepted(repo.path / "sub", reader)
    with pytest.raises(NotARepositoryError):
        accepted(repo.path / ".git", reader)
    with pytest.raises(NotARepositoryError):
        accepted(repo.path / ".git" / "objects", reader)
    assert reader.calls == []


def test_non_repository_and_missing_folder(tmp_path: Path, reader: RecordingReader):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(NotARepositoryError, match="not a Git repository"):
        accepted(plain, reader)
    with pytest.raises(NotARepositoryError):
        accepted(tmp_path / "missing", reader)


def test_git_file_pointing_outside(
    tmp_path: Path, git_env: dict[str, str], reader: RecordingReader
):
    separate = tmp_path / "separate"
    work = tmp_path / "work"
    subprocess.run(
        [GIT, "init", "-q", f"--separate-git-dir={separate}", str(work)],
        env=git_env,
        check=True,
        capture_output=True,
    )
    found = refused(work, reader)
    assert found == [(ReferenceKind.GIT_DIR, str(work.resolve() / ".git"), str(separate.resolve()))]
    assert reader.calls == []
    report = accepted(work, reader, [separate])
    assert report.git_dir == separate.resolve()


def test_git_link_pointing_outside(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    bare = make_repo("elsewhere.git", bare=True)
    work = bare.path.parent / "linked"
    work.mkdir()
    (work / ".git").symlink_to(bare.path)
    found = refused(work, reader)
    assert kinds(found) == {ReferenceKind.GIT_DIR}
    assert destinations(found) == {str(bare.path.resolve())}
    assert accepted(work, reader, [bare.path]).git_dir == bare.path.resolve()


def test_git_file_relative_inside(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    os.rename(repo.path / ".git", repo.path / "store")
    (repo.path / ".git").write_text("gitdir: store\n")
    assert accepted(repo.path, reader).git_dir == repo.path.resolve() / "store"


def test_invalid_git_file(make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path):
    top = tmp_path / "bad"
    top.mkdir()
    (top / ".git").write_text("nonsense\n")
    with pytest.raises(NotARepositoryError):
        accepted(top, reader)


def test_linked_worktree(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo, "main")
    worktree = repo.path.parent / "wt"
    repo.git("worktree", "add", "-q", str(worktree))
    entry = repo.path.resolve() / ".git" / "worktrees" / "wt"
    found = refused(worktree, reader)
    assert found == [(ReferenceKind.GIT_DIR, str(worktree.resolve() / ".git"), str(entry))]
    found = refused(worktree, reader, [entry])
    assert found == [
        (ReferenceKind.COMMON_DIR, str(entry / "commondir"), str(repo.path.resolve() / ".git"))
    ]
    report = accepted(worktree, reader, [repo.path])
    assert report.git_dir == entry
    assert report.common_dir == repo.path.resolve() / ".git"


def test_shared_clone(
    make_repo: Callable[..., TestRepo],
    reader: RecordingReader,
    git_env: dict[str, str],
    tmp_path: Path,
):
    source = committed(make_repo, "source")
    clone = tmp_path / "clone"
    subprocess.run(
        [GIT, "clone", "-q", "--shared", str(source.path), str(clone)],
        env=git_env,
        check=True,
        capture_output=True,
    )
    objects = source.path.resolve() / ".git" / "objects"
    found = refused(clone, reader)
    assert found == [
        (
            ReferenceKind.ALTERNATES,
            str(clone.resolve() / ".git" / "objects" / "info" / "alternates"),
            str(objects),
        )
    ]
    report = accepted(clone, reader, [objects])
    assert report.object_dirs == (clone.resolve() / ".git" / "objects", objects)


def test_alternates_nested_not_transitive(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    first = outside(tmp_path, "alt1")
    second = outside(tmp_path, "alt2")
    (first / "info").mkdir()
    (first / "info" / "alternates").write_text(f"{second}\n")
    (repo.path / ".git" / "objects" / "info" / "alternates").write_text(f"# note\n{first}\n")
    found = refused(repo.path, reader)
    assert destinations(found) == {str(first)}
    found = refused(repo.path, reader, [first])
    assert found == [(ReferenceKind.ALTERNATES, str(first / "info" / "alternates"), str(second))]
    report = accepted(repo.path, reader, [first, second])
    assert report.object_dirs[1:] == (first, second)


def test_alternates_relative_to_object_folder(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    inner = repo.path / "extra-objects"
    inner.mkdir()
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.write_text("../../extra-objects\n")
    report = accepted(repo.path, reader)
    assert report.object_dirs[1] == inner.resolve()
    escape = outside(tmp_path, "escape")
    alternates.write_text("../../../escape\n")
    assert destinations(refused(repo.path, reader)) == {str(escape)}


def test_alternates_loop_terminates(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    objects = repo.path.resolve() / ".git" / "objects"
    (objects / "info" / "alternates").write_text(f"{objects}\n.\n")
    assert accepted(repo.path, reader).object_dirs == (objects,)


def test_quoted_alternates_refused_even_when_allowed(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    target = outside(tmp_path)
    (repo.path / ".git" / "objects" / "info" / "alternates").write_text(f'"{target}"\n')
    found = refused(repo.path, reader, [target])
    assert found[0][0] == ReferenceKind.ALTERNATES
    assert found[0][2] == f'"{target}"'


def test_oversized_alternates_refused(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.write_bytes(b"#" * (LIMITS.small_file_bytes + 1))
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.TOO_LARGE}


def test_objects_folder_link_outside_not_looked_behind(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    target = outside(tmp_path, "objects-out")
    objects = repo.path / ".git" / "objects"
    os.rename(objects, target / "objects")
    objects.symlink_to(target / "objects")
    further = outside(tmp_path, "further")
    (target / "objects" / "info" / "alternates").write_text(f"{further}\n")
    found = refused(repo.path, reader)
    link = repo.path.resolve() / ".git" / "objects"
    assert found == [(ReferenceKind.SYMLINK, str(link), str(target / "objects"))]
    found = refused(repo.path, reader, [target / "objects"])
    assert destinations(found) == {str(further)}
    accepted(repo.path, reader, [target / "objects", further])


def test_include_refused_then_accepted(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    folder = outside(tmp_path)
    included = folder / "inc.config"
    included.write_text("[user]\n\tname = x\n")
    add_config(repo, "include.path", str(included))
    found = refused(repo.path, reader)
    config = str(repo.path.resolve() / ".git" / "config")
    assert found == [(ReferenceKind.INCLUDE, config, str(included))]
    assert included not in reader.calls
    report = accepted(repo.path, reader, [included])
    assert included in report.config_files


def test_include_if_with_false_condition_checked(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    included = outside(tmp_path) / "cond.config"
    included.write_text("")
    add_config(repo, "includeIf.gitdir:/nowhere/at/all/.path", str(included))
    add_config(repo, "includeIf.onbranch:nope.path", str(included))
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.INCLUDE}
    accepted(repo.path, reader, [included])


def test_include_nested_not_transitive(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    first = outside(tmp_path, "one") / "first.config"
    second = outside(tmp_path, "two") / "second.config"
    second.write_text("")
    first.write_text("[include]\n\tpath = ../two/second.config\n")
    add_config(repo, "include.path", str(first))
    found = refused(repo.path, reader, [first])
    assert found == [(ReferenceKind.INCLUDE, str(first), str(second))]
    assert second not in reader.calls
    report = accepted(repo.path, reader, [first, second])
    assert report.config_files[1:] == (first, second)


def test_include_nested_settings_checked(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    folder = outside(tmp_path)
    included = folder / "inc.config"
    mailmap = outside(tmp_path, "mm") / "mailmap"
    included.write_text(f"[mailmap]\n\tfile = {mailmap}\n")
    add_config(repo, "include.path", str(included))
    found = refused(repo.path, reader, [included])
    assert found == [(ReferenceKind.MAILMAP_FILE, str(included), str(mailmap))]


def test_include_relative_to_config_folder(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    (repo.path / ".git" / "extra.config").write_text("")
    add_config(repo, "include.path", "extra.config")
    report = accepted(repo.path, reader)
    assert repo.path.resolve() / ".git" / "extra.config" in report.config_files
    escape = outside(tmp_path, "escape") / "x.config"
    escape.write_text("")
    add_config(repo, "include.path", "../../escape/x.config")
    assert destinations(refused(repo.path, reader)) == {str(escape)}


def test_include_loop_terminates(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    git_dir = repo.path / ".git"
    (git_dir / "a.config").write_text("[include]\n\tpath = b.config\n")
    (git_dir / "b.config").write_text("[include]\n\tpath = a.config\n\tpath = config\n")
    add_config(repo, "include.path", "a.config")
    report = accepted(repo.path, reader)
    assert len(report.config_files) == 3


def test_include_missing_inside_ignored(
    make_repo: Callable[..., TestRepo], reader: RecordingReader
):
    repo = committed(make_repo)
    add_config(repo, "include.path", "missing.config")
    accepted(repo.path, reader)


@pytest.mark.parametrize("value", ["~/x.config", "~other/x.config", "%(prefix)/etc/x.config"])
def test_uncertain_include_refused(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, value: str
):
    repo = committed(make_repo)
    add_config(repo, "include.path", value)
    found = refused(repo.path, reader, [Path.home()])
    assert found == [(ReferenceKind.INCLUDE, str(repo.path.resolve() / ".git" / "config"), value)]


@pytest.mark.parametrize(
    ("key", "kind"),
    [
        ("core.worktree", ReferenceKind.CORE_WORKTREE),
        ("core.attributesFile", ReferenceKind.ATTRIBUTES_FILE),
        ("mailmap.file", ReferenceKind.MAILMAP_FILE),
        ("blame.ignoreRevsFile", ReferenceKind.BLAME_IGNORE_REVS_FILE),
        ("diff.orderFile", ReferenceKind.DIFF_ORDER_FILE),
    ],
)
def test_path_settings(
    make_repo: Callable[..., TestRepo],
    reader: RecordingReader,
    tmp_path: Path,
    key: str,
    kind: ReferenceKind,
):
    repo = committed(make_repo)
    target = outside(tmp_path) / "target"
    target.write_text("x\n")
    add_config(repo, key, str(target))
    found = refused(repo.path, reader)
    assert found == [(kind, str(repo.path.resolve() / ".git" / "config"), str(target))]
    accepted(repo.path, reader, [target])


@pytest.mark.parametrize("value", ["~/x", "%(prefix)/x", ":(optional)~/x"])
def test_uncertain_path_settings(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, value: str
):
    repo = committed(make_repo)
    add_config(repo, "mailmap.file", value)
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.MAILMAP_FILE}


def test_optional_prefix_path_checked(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    target = outside(tmp_path) / "x"
    add_config(repo, "core.attributesFile", f":(optional){target}")
    assert destinations(refused(repo.path, reader)) == {str(target)}


def test_relative_path_settings_inside(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    add_config(repo, "core.worktree", "..")
    add_config(repo, "mailmap.file", "mailmap")
    add_config(repo, "blame.ignoreRevsFile", "")
    accepted(repo.path, reader)


def test_relative_worktree_escape(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    escape = outside(tmp_path, "escape")
    add_config(repo, "core.worktree", "../../escape")
    assert refused(repo.path, reader)[0][:1] == (ReferenceKind.CORE_WORKTREE,)
    assert str(escape) in destinations(refused(repo.path, reader))


def test_ref_storage_location(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    refs = outside(tmp_path, "refs-out")
    add_config(repo, "extensions.refStorage", f"reftable://{refs}")
    assert refused(repo.path, reader) == [
        (ReferenceKind.REF_STORAGE, str(repo.path.resolve() / ".git" / "config"), str(refs))
    ]
    accepted(repo.path, reader, [refs])


def test_ref_storage_without_location_and_unknown_backend(
    make_repo: Callable[..., TestRepo], reader: RecordingReader
):
    repo = committed(make_repo)
    add_config(repo, "extensions.refStorage", "files")
    accepted(repo.path, reader)
    add_config(repo, "extensions.refStorage", "postgres://127.0.0.1:5432")
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.REF_STORAGE}


def test_reftable_repository_accepted(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path, git_env
):
    path = tmp_path / "rt"
    subprocess.run(
        [GIT, "init", "-q", "--ref-format=reftable", str(path)],
        env=git_env,
        check=True,
        capture_output=True,
    )
    accepted(path, reader)


def test_symlink_in_git_folder(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    folder = outside(tmp_path)
    (folder / "file").write_text("x")
    link = repo.path / ".git" / "info" / "exclude-link"
    link.symlink_to(folder / "file")
    assert refused(repo.path, reader) == [
        (ReferenceKind.SYMLINK, str(link.parent.resolve() / "exclude-link"), str(folder / "file"))
    ]
    accepted(repo.path, reader, [folder / "file"])


def test_symlink_inside_authorised_linked_folder(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    first = outside(tmp_path, "first")
    second = outside(tmp_path, "second")
    (first / "deeper").mkdir()
    (first / "deeper" / "onward").symlink_to(second)
    (repo.path / ".git" / "linked").symlink_to(first)
    found = refused(repo.path, reader, [first])
    assert found == [(ReferenceKind.SYMLINK, str(first / "deeper" / "onward"), str(second))]
    accepted(repo.path, reader, [first, second])


def test_symlinks_staying_inside_work(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    git_dir = repo.path / ".git"
    (git_dir / "head-link").symlink_to("HEAD")
    (git_dir / "top-link").symlink_to("..")
    (git_dir / "dangling").symlink_to("nothing-here")
    (repo.path / "dir").mkdir()
    (repo.path / "dir" / "back").symlink_to(git_dir)
    accepted(repo.path, reader)


def test_symlink_loop_refused(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    git_dir = repo.path / ".git"
    (git_dir / "loop-a").symlink_to("loop-b")
    (git_dir / "loop-b").symlink_to("loop-a")
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.SYMLINK}


def test_prefix_trap(make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path):
    repo = committed(make_repo, "repo")
    other = outside(tmp_path, "repo-other")
    (repo.path / ".git" / "objects" / "info" / "alternates").write_text(f"{other}\n")
    assert destinations(refused(repo.path, reader)) == {str(other)}
    assert destinations(refused(repo.path, reader, [tmp_path / "repo-o"])) == {str(other)}


def test_allowed_file_does_not_authorise_siblings(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    folder = outside(tmp_path)
    add_config(repo, "mailmap.file", str(folder / "b"))
    assert destinations(refused(repo.path, reader, [folder / "a"])) == {str(folder / "b")}


def test_named_pipe_refused_socket_ignored(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, monkeypatch: pytest.MonkeyPatch
):
    repo = committed(make_repo)
    git_dir = repo.path / ".git"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        monkeypatch.chdir(git_dir)
        server.bind("fsmonitor--daemon.ipc")
        accepted(repo.path, reader)
        os.mkfifo(git_dir / "pipe")
        found = refused(repo.path, reader)
        assert found == [
            (
                ReferenceKind.SPECIAL_FILE,
                str(git_dir.resolve() / "pipe"),
                str(git_dir.resolve() / "pipe"),
            )
        ]
    finally:
        server.close()


def test_named_pipe_as_config_refused(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    config = repo.path / ".git" / "config"
    config.unlink()
    os.mkfifo(config)
    assert kinds(refused(repo.path, reader)) == {ReferenceKind.SPECIAL_FILE}
    assert reader.calls == []


def test_oversized_config_refused(make_repo: Callable[..., TestRepo], reader: RecordingReader):
    repo = committed(make_repo)
    (repo.path / ".git" / "big.config").write_bytes(b"#" * (LIMITS.small_file_bytes + 1))
    add_config(repo, "include.path", "big.config")
    found = refused(repo.path, reader)
    assert kinds(found) == {ReferenceKind.TOO_LARGE}
    assert all(call.name != "big.config" for call in reader.calls)


def test_unreadable_config_refused(make_repo: Callable[..., TestRepo], tmp_path: Path):
    repo = committed(make_repo)

    def failing(path: Path) -> list[tuple[str, bytes]]:
        raise RuntimeError("cannot read")

    assert kinds(refused(repo.path, failing)) == {ReferenceKind.UNREADABLE}


def test_oversized_git_file_refused(tmp_path: Path, reader: RecordingReader):
    top = tmp_path / "big"
    top.mkdir()
    (top / ".git").write_bytes(b"gitdir: " + b"a" * LIMITS.small_file_bytes)
    assert kinds(refused(top, reader)) == {ReferenceKind.TOO_LARGE}


def test_submodule_folder_refused_then_accepted(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, git_env: dict[str, str]
):
    child = committed(make_repo, "child")
    parent = committed(make_repo, "parent")
    parent.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(child.path), "sub")
    sub = parent.path / "sub"
    modules = parent.path.resolve() / ".git" / "modules" / "sub"
    found = refused(sub, reader)
    assert found == [(ReferenceKind.GIT_DIR, str(sub.resolve() / ".git"), str(modules))]
    report = accepted(sub, reader, [modules])
    assert report.git_dir == modules
    accepted(parent.path, reader)


def test_every_refusal_listed(
    make_repo: Callable[..., TestRepo], reader: RecordingReader, tmp_path: Path
):
    repo = committed(make_repo)
    folder = outside(tmp_path)
    (repo.path / ".git" / "objects" / "info" / "alternates").write_text(f"{folder / 'o'}\n")
    add_config(repo, "include.path", str(folder / "i"))
    add_config(repo, "diff.orderFile", str(folder / "d"))
    (repo.path / ".git" / "l").symlink_to(folder / "s")
    found = refused(repo.path, reader)
    assert kinds(found) == {
        ReferenceKind.ALTERNATES,
        ReferenceKind.INCLUDE,
        ReferenceKind.DIFF_ORDER_FILE,
        ReferenceKind.SYMLINK,
    }
