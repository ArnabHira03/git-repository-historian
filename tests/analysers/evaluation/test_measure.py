from __future__ import annotations

import re
from pathlib import Path

import pytest

from git_repository_historian.analysers.models import (
    Analyser,
    DependencyChangeDetail,
    Detail,
    Event,
    EventTime,
    OwnershipShiftDetail,
    Person,
    ReleaseDetail,
    RevertDetail,
    Rule,
)
from tests.analysers.evaluation.__main__ import DEFAULT_FOLDER
from tests.analysers.evaluation.labels import (
    COMMIT_DETECTORS,
    REPOSITORIES,
    Kind,
    Release,
    Shift,
    no,
    yes,
)
from tests.analysers.evaluation.measure import (
    Score,
    measure_repository,
    score_commits,
    score_releases,
    score_sample,
    score_shifts,
)

YEAR_2020 = 1_590_000_000
SHORT = re.compile(r"[0-9a-f]{8,40}")


def _event(commit: str, *, commits: tuple[str, ...] = (), detail: Detail | None = None) -> Event:
    return Event(
        Analyser.REVERT,
        (Rule.REVERT_REFERENCE,),
        commit,
        YEAR_2020,
        EventTime.AUTHOR,
        commits or (commit,),
        detail or RevertDetail("0" * 40, None, None, None),
    )


def _score() -> Score:
    return Score("detector", ran=True, found=0)


def test_commit_scores_count_right_wrong_unjudged_and_missed() -> None:
    labels = (yes("aaaa1111", "a"), yes("bbbb2222", "b"), no("cccc3333", "c"))
    events = [_event("aaaa1111" + "0" * 32), _event("cccc3333" + "0" * 32), _event("d" * 40)]
    score = score_commits(_score(), events, labels)
    assert (score.right, score.wrong, score.caught, score.positives) == (1, 1, 1, 2)
    assert score.precision == 0.5
    assert score.recall == 0.5
    assert score.unjudged == ["d" * 40]
    assert score.missed == ["bbbb2222"]
    assert score.wrong_events == ["cccc3333 c"]


def test_sample_scores_look_inside_grouped_events() -> None:
    labels = (
        yes("aaaa1111", "a", Kind.MANIFEST),
        yes("bbbb2222", "b", Kind.CI),
        no("cccc3333", "c"),
        no("eeee5555", "e"),
    )
    detail = DependencyChangeDetail((), 2, True, "2020-05")
    grouped = _event(
        "f" * 40, commits=("aaaa1111" + "0" * 32, "cccc3333" + "1" * 32), detail=detail
    )
    score = score_sample(_score(), [grouped], labels)
    assert (score.right, score.wrong, score.caught, score.positives) == (1, 1, 1, 2)
    assert score.kinds == {"manifest": [1, 1], "ci": [0, 1]}
    assert score.missed == ["bbbb2222"]


def _person(name: str) -> Person:
    return Person(name.lower(), name, None, ())


def _shift(name: str) -> OwnershipShiftDetail:
    return OwnershipShiftDetail(_person("Old"), _person(name), 0.5, 0.6, 10, 10, 0, 1)


def test_shift_scores_match_name_and_year() -> None:
    labels = (
        Shift(("Ann", "Bob"), 2019, 2021, True, "takes over"),
        Shift(("Cid",), 2019, 2021, False, "brief"),
        Shift(("Dee",), 2010, 2011, True, "earlier"),
    )
    events = [
        _event("1" * 40, detail=_shift("Bob")),
        _event("2" * 40, detail=_shift("Cid")),
        _event("3" * 40, detail=_shift("Dee")),
    ]
    score = score_shifts(_score(), events, labels)
    assert (score.right, score.wrong, score.caught, score.positives) == (1, 1, 1, 2)
    assert score.unjudged == [f"Dee 2020 {'3' * 40}"]
    assert score.missed == ["Dee 2010"]


def test_release_scores_match_tag_names() -> None:
    labels = (Release("v1.0", True, "r"), Release("v1.1", True, "r"), Release("v2.dev", False, "d"))
    events = [
        _event("1" * 40, detail=ReleaseDetail("v1.0")),
        _event("2" * 40, detail=ReleaseDetail("v2.dev")),
        _event("3" * 40, detail=ReleaseDetail("v3.0")),
    ]
    score = score_releases(_score(), events, labels)
    assert (score.right, score.wrong, score.caught) == (1, 1, 1)
    assert score.unjudged == ["v3.0"]
    assert score.missed == ["v1.1"]


def test_empty_scores_have_no_rates() -> None:
    score = _score()
    assert score.precision is None
    assert score.recall is None


@pytest.mark.parametrize("name", sorted(REPOSITORIES))
def test_labels_are_well_formed(name: str) -> None:
    labels = REPOSITORIES[name]
    assert set(labels.commits) == set(COMMIT_DETECTORS)
    for judged in (*labels.commits.values(), labels.dependencies):
        commits = [label.commit for label in judged]
        assert len(commits) == len(set(commits))
        assert all(SHORT.fullmatch(commit) for commit in commits)
    for label in labels.dependencies:
        assert (label.kind is not None) == label.event
    names = [label.name for label in labels.releases]
    assert len(names) == len(set(names))
    for shift in labels.shifts:
        assert shift.first_year <= shift.last_year


@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(REPOSITORIES))
def test_every_detection_on_real_history_is_judged(name: str) -> None:
    folder = Path(DEFAULT_FOLDER)
    if not (folder / f"{name}.git").is_dir():
        pytest.skip(f"no clone of {name} in {folder}")
    report = measure_repository(folder, name)
    assert {score["detector"]: score["unjudged"] for score in report["scores"]} == {
        detector.value: []
        for detector in (
            *COMMIT_DETECTORS,
            Analyser.DEPENDENCY_CHANGE,
            Analyser.OWNERSHIP_SHIFT,
            Analyser.RELEASE,
        )
    }
