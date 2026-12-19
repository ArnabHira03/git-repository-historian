from __future__ import annotations

from collections.abc import Callable

import pytest

from git_repository_historian.models import ObjectFormat
from git_repository_historian.reader.blame_parser import (
    PorcelainLine,
    parse_porcelain,
    unquote_path,
)
from git_repository_historian.reader.errors import ParseError
from tests.conftest import TestRepo

OP = "blame"
CONFIG = (
    "-c",
    "blame.markIgnoredLines=true",
    "-c",
    "blame.markUnblamableLines=true",
    "-c",
    "core.quotePath=true",
)


def porcelain(repo: TestRepo, path: str, *args: str) -> bytes:
    return repo.git_bytes(*CONFIG, "blame", "--porcelain", *args, "HEAD", "--", path)


def parse(data: bytes, fmt: ObjectFormat = ObjectFormat.SHA1) -> tuple[PorcelainLine, ...]:
    return parse_porcelain(data, fmt, operation=OP)


def test_repeated_commits_and_boundary(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    second = repo.commit_file("a.txt", "one\nTWO\nthree\nfour\n")
    lines = parse(porcelain(repo, "a.txt"))
    assert [line.final_line for line in lines] == [1, 2, 3, 4]
    assert [line.origin_commit for line in lines] == [first, second, first, second]
    assert [line.content for line in lines] == [b"one", b"TWO", b"three", b"four"]
    assert [line.origin_line for line in lines] == [1, 2, 3, 4]
    assert [line.boundary for line in lines] == [True, False, True, False]
    assert all(line.origin_path.raw == b"a.txt" for line in lines)
    assert not any(line.ignored or line.unblamable for line in lines)


def test_group_with_several_lines(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "".join(f"{n}\n" for n in range(1, 8)))
    data = porcelain(repo, "a.txt")
    assert f"{commit} 1 1 7\n".encode() in data
    lines = parse(data)
    assert len(lines) == 7
    assert all(line.origin_commit == commit and line.boundary for line in lines)
    assert lines[-1].content == b"7"


def test_range(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "".join(f"{n}\n" for n in range(1, 8)))
    lines = parse(porcelain(repo, "a.txt", "-L3,5"))
    assert [line.final_line for line in lines] == [3, 4, 5]
    assert [line.content for line in lines] == [b"3", b"4", b"5"]


def test_origin_in_other_files(repo: TestRepo) -> None:
    block = "".join(f"this is a long moved line number {n}\n" for n in range(6))
    other = "".join(f"another long copied line number {n}\n" for n in range(6))
    first = repo.commit_file("a.txt", block)
    repo.write("c.txt", other)
    second = repo.commit("add c")
    repo.write("a.txt", "kept\n")
    repo.write("b.txt", block + "fresh\n" + other)
    third = repo.commit("move")
    lines = parse(porcelain(repo, "b.txt", "-M", "-C", "-C"))
    assert {line.origin_path.raw for line in lines[:6]} == {b"a.txt"}
    assert {line.origin_commit for line in lines[:6]} == {first}
    assert lines[6].origin_commit == third and lines[6].origin_path.raw == b"b.txt"
    assert {line.origin_path.raw for line in lines[7:]} == {b"c.txt"}
    assert {line.origin_commit for line in lines[7:]} == {second}
    assert [line.origin_line for line in lines[7:]] == list(range(1, 7))


def test_quoted_and_odd_names(repo: TestRepo) -> None:
    names = ['we"ird\tname.txt', "é back\\slash.txt", "-dash.txt", "sp ace.txt"]
    for name in names:
        repo.write(name, "x\n")
    repo.commit()
    for name in names:
        data = porcelain(repo, name)
        lines = parse(data)
        assert lines[0].origin_path.raw == name.encode()
        assert lines[0].origin_path.text == name
    assert b'filename "we\\"ird\\tname.txt"' in porcelain(repo, names[0])
    assert b'filename "\\303\\251 back\\\\slash.txt"' in porcelain(repo, names[1])


def test_ignored_and_unblamable(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\nb\nc\n")
    second = repo.commit_file("a.txt", "a\nB\nc\nd\n")
    data = porcelain(repo, "a.txt", f"--ignore-rev={second}")
    assert b"\nignored\n" in data and b"\nunblamable\n" in data
    lines = parse(data)
    assert [line.ignored for line in lines] == [False, True, False, False]
    assert [line.unblamable for line in lines] == [False, False, False, True]
    assert lines[1].origin_commit == first
    assert lines[3].origin_commit == second


def test_ignored_group_marks_every_line(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "".join(f"{n}\n" for n in range(6)))
    second = repo.commit_file("a.txt", "".join(f"{n}x\n" for n in range(6)))
    lines = parse(porcelain(repo, "a.txt", f"--ignore-rev={second}"))
    assert len(lines) == 6
    assert all(line.ignored for line in lines)


def test_no_trailing_newline_and_tabs_in_content(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "one\n\ttab\tline\nlast")
    lines = parse(porcelain(repo, "a.txt"))
    assert [line.content for line in lines] == [b"one", b"\ttab\tline", b"last"]


def test_sha256(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("s", object_format="sha256")
    commit = repo.commit_file("a.txt", "a\nb\n")
    lines = parse(porcelain(repo, "a.txt"), ObjectFormat.SHA256)
    assert [line.origin_commit for line in lines] == [commit, commit]
    with pytest.raises(ParseError):
        parse(porcelain(repo, "a.txt"), ObjectFormat.SHA1)


def test_empty() -> None:
    assert parse(b"") == ()


ID = "a" * 40
GOOD = f"{ID} 1 1 1\nfilename a.txt\n\tx\n".encode()


@pytest.mark.parametrize(
    "data",
    [
        b"garbage\n",
        f"{ID} 1 1\nfilename a.txt\n\tx\n".encode(),
        f"{ID} 1 1 1\n\tx\n".encode(),
        f"{ID} 1 1 2\nfilename a.txt\n\tx\n".encode(),
        f"{ID} 1 1 1\nfilename a.txt\n".encode(),
        f"{ID} 0 1 1\nfilename a.txt\n\tx\n".encode(),
        f"{ID} 1 x 1\nfilename a.txt\n\tx\n".encode(),
        f'{ID} 1 1 1\nfilename "a\\q"\n\tx\n'.encode(),
        f'{ID} 1 1 1\nfilename "abc\n\tx\n'.encode(),
        f"{ID} 1 1 1\nfilename \n\tx\n".encode(),
        GOOD + f"{ID} 2 3 1\n\ty\n".encode(),
        GOOD + f"{'b' * 40} 2 2\n\ty\n".encode(),
        f"{ID} 1 1 1\nfilename a.txt\n\n\tx\n".encode(),
    ],
)
def test_malformed(data: bytes) -> None:
    with pytest.raises(ParseError):
        parse(data)


def test_unquote() -> None:
    assert unquote_path(b'"a\\"b\\\\c\\t\\n\\001"', operation=OP) == b'a"b\\c\t\n\x01'
    assert unquote_path(b"plain", operation=OP) == b"plain"
    with pytest.raises(ParseError):
        unquote_path(b'"\\400"', operation=OP)
