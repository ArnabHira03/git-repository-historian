from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import TestRepo


@pytest.fixture
def opened(repo: TestRepo, tmp_path: Path) -> Callable[..., RedactingReader]:
    def factory(**options: Any) -> RedactingReader:
        return RedactingReader(repo.path, key_folder=tmp_path / "keys", **options)

    return factory
