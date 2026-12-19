from __future__ import annotations

from typing import cast

import pytest

from git_repository_historian.models import ObjectFormat
from git_repository_historian.reader.arguments import (
    check_any_object_id,
    check_int,
    check_line_range,
    check_object_id,
    check_ref_name,
    check_repo_path,
    check_revision_text,
    split_revision,
)
from git_repository_historian.reader.errors import RequestError

SHA1 = "a" * 40
SHA256 = "b" * 64


def test_object_id_accepts_exact_lowercase_hex() -> None:
    assert check_object_id(SHA1, ObjectFormat.SHA1) == SHA1
    assert check_object_id(SHA256, ObjectFormat.SHA256) == SHA256
    assert check_any_object_id(SHA1) == SHA1
    assert check_any_object_id(SHA256) == SHA256


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a" * 39,
        "a" * 41,
        "A" * 40,
        "g" * 40,
        "-" + "a" * 39,
        "^" + "a" * 39,
        "a" * 39 + "\n",
        "b" * 64,
        "HEAD",
        "--all",
    ],
)
def test_object_id_refuses_anything_else(value: str) -> None:
    with pytest.raises(RequestError):
        check_object_id(value, ObjectFormat.SHA1)


def test_object_id_refuses_non_string() -> None:
    with pytest.raises(RequestError):
        check_object_id(cast(str, b"a" * 40), ObjectFormat.SHA1)
    with pytest.raises(RequestError):
        check_any_object_id("a" * 50)


@pytest.mark.parametrize(
    "value",
    ["HEAD", "main", "refs/heads/main", "refs/heads/--all", "v1.0", "HEAD~2", "a^2"],
)
def test_revision_text_accepts_names(value: str) -> None:
    assert check_revision_text(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "--all",
        "--output=FILE",
        "--contents=FILE",
        "-n1",
        "^HEAD",
        ":/x",
        ":/fix bug",
        "a^{/x}",
        "HEAD^{/needle}",
        "HEAD:path",
        "main..dev",
        "main...dev",
        "a\0b",
        "a\nb",
        "a\rb",
        "a\tb",
        "a\x7fb",
        "x" * 5000,
        "HEAD@{1}",
        "main@{2}",
        "@{upstream}",
        "@{-1}",
        "main@{yesterday}",
    ],
)
def test_revision_text_refuses_injection(value: str) -> None:
    with pytest.raises(RequestError):
        check_revision_text(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("HEAD", ("HEAD", "")),
        ("main", ("main", "")),
        ("refs/heads/main", ("refs/heads/main", "")),
        ("v1.0", ("v1.0", "")),
        ("HEAD~2", ("HEAD", "~2")),
        ("a^2", ("a", "^2")),
        ("main~1^2~3", ("main", "~1^2~3")),
        ("main~^", ("main", "~^")),
        ("@", ("HEAD", "")),
        ("@~1", ("HEAD", "~1")),
        ("x^{commit}", ("x", "^{commit}")),
        ("x^{}", ("x", "^{}")),
        (SHA1 + "~1", (SHA1, "~1")),
        ("main~123456", ("main", "~123456")),
    ],
)
def test_split_revision(value: str, expected: tuple[str, str]) -> None:
    assert split_revision(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "~1",
        "^1",
        "main^@",
        "main^!",
        "main^-",
        "main^-1",
        "main^{tree}",
        "main^{blob}",
        "main~x",
        "main~1234567",
        "main~1x",
        "",
        "--all",
        "^HEAD",
        "HEAD:path",
        "a^{/x}",
        "main..dev",
        "a\nb",
        "HEAD@{1}",
        "main@{2}",
        "@{upstream}",
        "@{-1}",
        "main@{yesterday}",
        "x" * 5000,
    ],
)
def test_split_revision_refuses(value: str) -> None:
    with pytest.raises(RequestError):
        split_revision(value)


@pytest.mark.parametrize("value", ["HEAD", "refs/heads/main", "refs/remotes/origin/HEAD"])
def test_ref_name_accepts_full_names(value: str) -> None:
    assert check_ref_name(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "main",
        "--all",
        "refs/heads/a..b",
        "refs/heads/a b",
        "refs/heads/a:b",
        "refs/heads/a@{1}",
        "refs/heads/",
        "refs/heads/a.lock",
        "refs/heads/a\nb",
        "refs//heads",
    ],
)
def test_ref_name_refuses_others(value: str) -> None:
    with pytest.raises(RequestError):
        check_ref_name(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a", b"a"),
        ("dir/file.txt", b"dir/file.txt"),
        ("--all", b"--all"),
        ("--output=FILE", b"--output=FILE"),
        ("*.txt", b"*.txt"),
        (":(top)a", b":(top)a"),
        ("name\nwith newline", b"name\nwith newline"),
        (b"\xff\xfe", b"\xff\xfe"),
        ("café", "café".encode()),
        (".hidden", b".hidden"),
        ("a/...", b"a/..."),
    ],
)
def test_repo_path_accepts_relative_paths(value: str | bytes, expected: bytes) -> None:
    assert check_repo_path(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        b"",
        "/abs",
        "/etc/passwd",
        "../a",
        "a/../b",
        "a/..",
        "./a",
        "a/./b",
        ".",
        "..",
        "a//b",
        "a/",
        "a\0b",
        b"a\0b",
    ],
)
def test_repo_path_refuses_escapes(value: str | bytes) -> None:
    with pytest.raises(RequestError):
        check_repo_path(value)


def test_repo_path_refuses_other_types() -> None:
    with pytest.raises(RequestError):
        check_repo_path(cast(str, 5))


def test_check_int() -> None:
    assert check_int(3, minimum=1, maximum=5, name="n") == 3
    for bad in (0, 6):
        with pytest.raises(RequestError):
            check_int(bad, minimum=1, maximum=5, name="n")
    for wrong in (True, False, 2.0, "2", None):
        with pytest.raises(RequestError):
            check_int(cast(int, wrong), minimum=0, maximum=5, name="n")


def test_check_line_range() -> None:
    assert check_line_range(1, 1) == (1, 1)
    assert check_line_range(2, 10) == (2, 10)
    for start, end in ((0, 1), (5, 4), (-1, 3), (1, 0)):
        with pytest.raises(RequestError):
            check_line_range(start, end)
    with pytest.raises(RequestError):
        check_line_range(True, 2)
