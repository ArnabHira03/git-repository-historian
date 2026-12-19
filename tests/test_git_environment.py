from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.reader.errors import (
    NotARepositoryError,
    RepositoryError,
    RequestError,
    UnsupportedGitError,
)
from git_repository_historian.reader.git import (
    ENVIRONMENT_KEYS,
    MIN_GIT_VERSION,
    NULL_DEVICE,
    STANDARD_GIT_LOCATIONS,
    GitExecutable,
    GitRunner,
    build_environment,
    cmd_diff_tree_patch,
    cmd_snapshot_refs,
    config_list_file,
    find_git,
    read_safe_directories,
    verify_trusted,
)
from git_repository_historian.reader.limits import Limits
from tests.conftest import TestRepo

EXPECTED_BASE = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": NULL_DEVICE,
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_GRAFT_FILE": NULL_DEVICE,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_LITERAL_PATHSPECS": "1",
    "LC_ALL": "C",
    "GIT_CONFIG_COUNT": "0",
}


def write_script(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(0o700)
    return path


def env_dump_script(folder: Path) -> tuple[Path, Path]:
    out = folder / "env.json"
    script = write_script(
        folder / "fake-git",
        f"#!{os.path.realpath(sys.executable)} -I\n"
        "import json, os, sys\n"
        f"open({str(out)!r}, 'w').write(json.dumps("
        "{'env': dict(os.environ), 'argv': sys.argv[1:], 'cwd': os.getcwd()}))\n",
    )
    return script, out


def test_build_environment_is_exactly_the_allowlist() -> None:
    env = build_environment(())
    assert env == EXPECTED_BASE
    assert set(env) == ENVIRONMENT_KEYS


def test_build_environment_forwards_safe_directories_in_order() -> None:
    env = build_environment(("/a", "", "*", "/b c"))
    assert env["GIT_CONFIG_COUNT"] == "4"
    assert [env[f"GIT_CONFIG_KEY_{i}"] for i in range(4)] == ["safe.directory"] * 4
    assert [env[f"GIT_CONFIG_VALUE_{i}"] for i in range(4)] == ["/a", "", "*", "/b c"]
    extra = set(env) - ENVIRONMENT_KEYS
    assert extra == {f"GIT_CONFIG_{kind}_{i}" for kind in ("KEY", "VALUE") for i in range(4)}


def test_build_environment_refuses_nul() -> None:
    with pytest.raises(RepositoryError):
        build_environment(("a\0b",))


def test_find_git_uses_standard_location() -> None:
    git = find_git()
    assert git.path.is_absolute()
    assert git.version >= MIN_GIT_VERSION
    assert any(git.path == loc.resolve() for loc in STANDARD_GIT_LOCATIONS if loc.exists())


def test_find_git_ignores_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_script(tmp_path / "git", "#!/bin/sh\necho 'git version 9.9.9'\n")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert find_git().path != tmp_path / "git"


def test_find_git_configured_resolves_links(tmp_path: Path) -> None:
    link = tmp_path / "git-link"
    link.symlink_to("/usr/bin/git")
    git = find_git(link)
    assert git.path == Path("/usr/bin/git").resolve()


def test_find_git_refuses_relative_path() -> None:
    with pytest.raises(UnsupportedGitError):
        find_git(Path("usr/bin/git"))


def test_find_git_refuses_missing(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedGitError):
        find_git(tmp_path / "nothing")


def test_find_git_refuses_old_version(tmp_path: Path) -> None:
    script = write_script(tmp_path / "git", "#!/bin/sh\necho 'git version 2.30.1'\n")
    with pytest.raises(UnsupportedGitError, match="too old"):
        find_git(script)


def test_find_git_accepts_new_fake_version(tmp_path: Path) -> None:
    script = write_script(tmp_path / "git", "#!/bin/sh\necho 'git version 2.45.0.windows.1'\n")
    assert find_git(script).version == (2, 45, 0)


def test_find_git_refuses_unparseable_version(tmp_path: Path) -> None:
    script = write_script(tmp_path / "git", "#!/bin/sh\necho 'hello'\n")
    with pytest.raises(UnsupportedGitError):
        find_git(script)


def test_find_git_refuses_writable_by_others(tmp_path: Path) -> None:
    script = write_script(tmp_path / "git", "#!/bin/sh\necho 'git version 2.50.0'\n")
    script.chmod(0o770)
    with pytest.raises(UnsupportedGitError, match="writable"):
        find_git(script)


def test_find_git_refuses_writable_folder(tmp_path: Path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    script = write_script(folder / "git", "#!/bin/sh\necho 'git version 2.50.0'\n")
    folder.chmod(0o777)
    try:
        with pytest.raises(UnsupportedGitError, match="writable"):
            find_git(script)
    finally:
        folder.chmod(0o700)


def test_find_git_refuses_non_executable(tmp_path: Path) -> None:
    script = tmp_path / "git"
    script.write_text("#!/bin/sh\necho 'git version 2.50.0'\n")
    script.chmod(0o600)
    with pytest.raises(UnsupportedGitError):
        find_git(script)
    with pytest.raises(UnsupportedGitError):
        find_git(tmp_path)


def test_find_git_runs_version_with_clean_environment(tmp_path: Path) -> None:
    script, out = env_dump_script(tmp_path)
    with pytest.raises(UnsupportedGitError):
        find_git(script)
    dumped = json.loads(out.read_text())
    assert dumped["env"] == EXPECTED_BASE
    assert dumped["argv"] == ["--no-pager", "version"]


def test_runner_environment_is_exact(tmp_path: Path, repo: TestRepo) -> None:
    script, out = env_dump_script(tmp_path)
    git = GitExecutable(script, (2, 56, 1))
    git_dir = repo.path / ".git"
    runner = GitRunner(git, git_dir, limits=Limits(), safe_directories=("/x", ""))
    runner.run(cmd_snapshot_refs(), operation="test")
    dumped = json.loads(out.read_text())
    assert dumped["env"] == build_environment(("/x", ""))
    assert dumped["cwd"] == str(git_dir)
    argv = dumped["argv"]
    assert argv[:3] == ["--no-pager", "--bare", f"--git-dir={git_dir}"]
    assert argv[argv.index("for-each-ref") - 1] != "-c"
    settings = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"]
    for expected in (
        "advice.graftFileDeprecated=false",
        f"core.attributesFile={NULL_DEVICE}",
        f"diff.orderFile={NULL_DEVICE}",
        "core.commitGraph=false",
        f"core.bigFileThreshold={Limits().diff_file_bytes}",
        "core.fsmonitor=false",
        "mailmap.file=",
        "mailmap.blob=",
        "log.showSignature=false",
        "color.ui=false",
    ):
        assert expected in settings


def test_runner_mailmap_blob(tmp_path: Path, repo: TestRepo) -> None:
    script, out = env_dump_script(tmp_path)
    git = GitExecutable(script, (2, 56, 1))
    runner = GitRunner(git, repo.path / ".git", limits=Limits(), safe_directories=())
    blob = "c" * 40 + ":.mailmap"
    mapped = runner.with_mailmap(blob)
    assert mapped.mailmap_blob == blob
    mapped.run(cmd_snapshot_refs(), operation="test")
    assert f"mailmap.blob={blob}" in json.loads(out.read_text())["argv"]
    with pytest.raises(RequestError):
        runner.with_mailmap("HEAD:.mailmap")
    with pytest.raises(RequestError):
        runner.with_mailmap("c" * 40 + ":other")


def test_hostile_parent_environment_has_no_effect(
    tmp_path: Path, repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = repo.commit_file("a.txt", "one\n")
    repo.commit_file("a.txt", "two\n")
    git = find_git()
    runner = GitRunner(git, repo.path / ".git", limits=Limits(), safe_directories=())
    baseline_refs = runner.run(cmd_snapshot_refs(), operation="t").stdout
    head = repo.rev()
    baseline_patch = runner.run(cmd_diff_tree_patch(head, first), operation="t").stdout

    marker = tmp_path / "marker"
    evil = write_script(tmp_path / "evil", f"#!/bin/sh\n/usr/bin/touch {marker}\n")
    evil_bin = tmp_path / "evilbin"
    evil_bin.mkdir()
    write_script(evil_bin / "git", f"#!/bin/sh\n/usr/bin/touch {marker}\n")
    other = tmp_path / "other"
    other.mkdir()
    hostile = {
        "GIT_DIR": str(other),
        "GIT_WORK_TREE": str(other),
        "GIT_OBJECT_DIRECTORY": str(other),
        "GIT_INDEX_FILE": str(other / "index"),
        "GIT_CONFIG_PARAMETERS": f"'core.pager'='{evil}' 'diff.external'='{evil}'",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "diff.external",
        "GIT_CONFIG_VALUE_0": str(evil),
        "GIT_EXTERNAL_DIFF": str(evil),
        "GIT_PAGER": str(evil),
        "PAGER": str(evil),
        "GIT_TRACE": str(tmp_path / "trace"),
        "GIT_TRACE2_EVENT": str(tmp_path / "trace2"),
        "LD_PRELOAD": str(tmp_path / "missing.so"),
        "PATH": str(evil_bin),
        "HOME": str(other),
        "GIT_REPLACE_REF_BASE": "refs/heads/",
        "GIT_SSH_COMMAND": str(evil),
    }
    for key, value in hostile.items():
        monkeypatch.setenv(key, value)
    assert find_git().path == git.path
    hostile_runner = GitRunner(find_git(), repo.path / ".git", limits=Limits(), safe_directories=())
    assert hostile_runner.run(cmd_snapshot_refs(), operation="t").stdout == baseline_refs
    patch = hostile_runner.run(cmd_diff_tree_patch(head, first), operation="t")
    assert patch.stdout == baseline_patch
    assert patch.returncode == 0
    assert not marker.exists()
    assert not (tmp_path / "trace").exists()
    assert not (tmp_path / "trace2").exists()
    assert list(other.iterdir()) == []


def test_read_safe_directories_order_and_expansion(tmp_path: Path) -> None:
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    (xdg / "git").mkdir(parents=True)
    home.mkdir()
    (xdg / "git" / "config").write_text("[safe]\n\tdirectory = /from/xdg\n")
    (home / ".gitconfig").write_text(
        "[safe]\n\tdirectory = /first\n\tdirectory =\n\tdirectory = ~/repo\n\tdirectory = *\n"
    )
    git = find_git()
    entries = read_safe_directories(
        git, environ={"HOME": str(home), "XDG_CONFIG_HOME": str(xdg), "PATH": "/nonexistent"}
    )
    assert entries[-5:] == ("/from/xdg", "/first", "", f"{home}/repo", "*")


def test_read_safe_directories_empty(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    entries = read_safe_directories(
        find_git(), environ={"HOME": str(home), "XDG_CONFIG_HOME": str(home / "x")}
    )
    assert all(isinstance(entry, str) for entry in entries)


def test_read_safe_directories_environment(tmp_path: Path) -> None:
    script, out = env_dump_script(tmp_path)
    read_safe_directories(
        GitExecutable(script, (2, 56, 1)),
        environ={"HOME": "/h", "XDG_CONFIG_HOME": "/x", "GIT_DIR": "/evil", "PATH": "/p"},
    )
    env = json.loads(out.read_text())["env"]
    expected = dict(EXPECTED_BASE)
    del expected["GIT_CONFIG_NOSYSTEM"]
    del expected["GIT_CONFIG_GLOBAL"]
    expected.update({"HOME": "/h", "XDG_CONFIG_HOME": "/x", "GIT_DIR": NULL_DEVICE})
    assert env == expected


def test_verify_trusted_on_repository(repo: TestRepo) -> None:
    repo.commit_file("a", "a\n")
    git = find_git()
    assert verify_trusted(git, repo.path, ()) == (repo.path / ".git").resolve()


def test_verify_trusted_on_bare_repository(make_repo: Callable[..., TestRepo]) -> None:
    bare = make_repo("bare", bare=True)
    assert verify_trusted(find_git(), bare.path, ()) == bare.path.resolve()


def test_verify_trusted_with_safe_directories(repo: TestRepo) -> None:
    git = find_git()
    assert verify_trusted(git, repo.path, ("", str(repo.path), "*")) == (
        (repo.path / ".git").resolve()
    )


def test_verify_trusted_on_non_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(NotARepositoryError):
        verify_trusted(find_git(), plain, ())
    with pytest.raises(NotARepositoryError):
        verify_trusted(find_git(), tmp_path / "missing", ())
    with pytest.raises(NotARepositoryError):
        verify_trusted(find_git(), Path("relative"), ())


def test_config_list_file(repo: TestRepo, tmp_path: Path) -> None:
    config = tmp_path / "conf"
    config.write_bytes(
        b'[core]\n\tbare = false\n[include]\n\tpath = /etc/elsewhere\n[weird "Sub Section"]\n'
        b"\tflag\n\tvalue = a\\nb\n"
    )
    entries = config_list_file(find_git(), config, limits=Limits())
    assert entries == (
        ("core.bare", b"false"),
        ("include.path", b"/etc/elsewhere"),
        ("weird.Sub Section.flag", b""),
        ("weird.Sub Section.value", b"a\nb"),
    )


def test_config_list_file_does_not_follow_includes(tmp_path: Path) -> None:
    included = tmp_path / "inc"
    included.write_text("[secret]\n\tkey = hidden\n")
    config = tmp_path / "conf"
    config.write_text(f"[include]\n\tpath = {included}\n")
    entries = config_list_file(find_git(), config, limits=Limits())
    assert entries == (("include.path", str(included).encode()),)


def test_config_list_file_failures(tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.write_text("[unclosed\n")
    with pytest.raises(RepositoryError):
        config_list_file(find_git(), bad, limits=Limits())
    with pytest.raises(RepositoryError):
        config_list_file(find_git(), tmp_path / "missing", limits=Limits())
    with pytest.raises(RepositoryError):
        config_list_file(find_git(), Path("relative"), limits=Limits())


def test_config_list_file_runs_outside_repository(tmp_path: Path) -> None:
    script, out = env_dump_script(tmp_path)
    assert (
        config_list_file(GitExecutable(script, (2, 56, 1)), tmp_path / "c", limits=Limits()) == ()
    )
    dumped = json.loads(out.read_text())
    assert dumped["env"] == dict(EXPECTED_BASE, GIT_DIR=NULL_DEVICE)
    assert dumped["argv"] == [
        "--no-pager",
        "config",
        f"--file={tmp_path / 'c'}",
        "--no-includes",
        "--list",
        "-z",
    ]
    assert dumped["cwd"] == "/"


def test_git_executable_folder_permissions_are_checked() -> None:
    git = find_git()
    mode = os.stat(git.path.parent).st_mode
    assert not mode & (stat.S_IWGRP | stat.S_IWOTH)
