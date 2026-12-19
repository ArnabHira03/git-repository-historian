from __future__ import annotations

import tracemalloc
from pathlib import Path

import pytest

from git_repository_historian.models import Completeness
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import isolated_git_env
from tests.test_scale import generate

pytestmark = pytest.mark.slow


def peak(folder: Path, commits: int) -> int:
    folder.mkdir()
    generate(folder / "repo", commits, isolated_git_env(folder / "home"))
    tracemalloc.start()
    try:
        reader = RedactingReader(folder / "repo", key_folder=folder / "keys")
        with reader.commits(reader.snapshot()) as stream:
            delivered = sum(1 for _ in stream)
        _, found = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert delivered == commits
    assert stream.summary is not None
    assert stream.summary.certainty.completeness is Completeness.COMPLETE
    return found


def test_peak_memory_is_flat(tmp_path: Path) -> None:
    small = peak(tmp_path / "small", 2_000)
    large = peak(tmp_path / "large", 20_000)
    print(f"\n[scale] redacted peak bytes: {small} for 2,000 and {large} for 20,000")
    assert large <= 1.5 * small
