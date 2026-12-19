from __future__ import annotations

from tests.conftest import TestRepo


def test_repo_fixture_is_deterministic(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    assert len(first) == 40
    assert repo.git("symbolic-ref", "HEAD") == "refs/heads/main"
    assert repo.git("log", "-1", "--format=%an %at") == "Test Author 1700000060"
