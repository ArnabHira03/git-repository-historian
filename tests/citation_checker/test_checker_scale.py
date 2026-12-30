from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from git_repository_historian.answerer.answer import answer
from git_repository_historian.answerer.models import CitationResult, CitationStatus
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.citation_checker.check import CHECK_SECONDS, check_citations
from git_repository_historian.models import Reachability
from git_repository_historian.retriever.retrieve import retrieve
from git_repository_historian.store.sync import IndexOptions
from tests.analysers.scale_history import FOLDER, generate_history
from tests.citation_checker.conftest import REASON_CHECK
from tests.citation_checker.evaluation.measure import CitesEverything
from tests.conftest import TestRepo
from tests.test_scale import Recorder, report

pytestmark = pytest.mark.slow

COMMITS = 20_000


def test_the_check_finishes_in_time_on_a_large_history(
    tmp_path: Path, git_env: dict[str, str], record_property: Recorder
) -> None:
    repo = TestRepo(tmp_path / "repo", git_env)
    generate_history(repo.path, COMMITS, git_env)
    options = IndexOptions(
        index_folder=tmp_path / "index",
        key_folder=tmp_path / "keys",
        settings_folder=tmp_path / "settings",
    )
    found = retrieve(repo.path, f"How has {FOLDER} evolved over time?", options=options)
    with patch(REASON_CHECK, return_value=True):
        given = answer(found, CitesEverything(), AnswererSettings())
    assert len(given.commits) > 5 and given.reasons
    for state in ("reachable", "abandoned"):
        if state == "abandoned":
            root = repo.git("rev-list", "--max-parents=0", "main").strip()
            names = repo.git("for-each-ref", "--format=%(refname)").split()
            repo.git("update-ref", "refs/heads/root", root)
            repo.git("symbolic-ref", "HEAD", "refs/heads/root")
            repo.git("update-ref", "--stdin", input="".join(f"delete {x}\n" for x in names))
        begun = time.perf_counter()
        checked = check_citations(given, found, repo.path, options)
        seconds = time.perf_counter() - begun
        shown = {"state": state, "commits": len(given.commits), "seconds": round(seconds, 3)}
        report(record_property, "checker", shown)
        assert seconds < CHECK_SECONDS
        assert checked.citations.status is CitationStatus.CHECKED
        assert {item.result for item in checked.citations.quotes} == {CitationResult.VERIFIED}
        assert replace(checked, citations=given.citations, notes=given.notes) == given
        reached = {item.reachability for item in checked.citations.commits}
        assert (Reachability.UNREACHABLE in reached) is (state == "abandoned")
