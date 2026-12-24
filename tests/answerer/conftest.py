from __future__ import annotations

from collections.abc import Callable

import pytest

from git_repository_historian.retriever.models import Retrieval
from git_repository_historian.retriever.retrieve import retrieve
from tests.store.conftest import Store, store

__all__ = ["Ask", "ask", "store"]

Ask = Callable[..., Retrieval]


@pytest.fixture
def ask(store: Store) -> Ask:
    return lambda question, **values: retrieve(
        store.repo.path, question, **{"options": store.options, **values}
    )
