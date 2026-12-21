from __future__ import annotations

from collections.abc import Iterator

import pytest

from git_repository_historian.analysers.events import events
from git_repository_historian.analysers.models import (
    Analyser,
    Detection,
    EventTime,
    LargeChangeDetail,
    ModuleSplitDetail,
    Note,
    NoteKind,
    RestructureDetail,
    RevertDetail,
    Rule,
)
from git_repository_historian.analysers.settings import (
    AnalyserSettings,
    DetectorRules,
    LargeChangeRules,
)
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Visibility
from tests.conftest import TestRepo
from tests.store.conftest import Store

SETTINGS = AnalyserSettings()
SMALL_BASELINE = AnalyserSettings(
    detectors=DetectorRules(large_change=LargeChangeRules(minimum_commits=20))
)
MISSING = "f" * 40


def opened(store: Store) -> Iterator[ReadView]:
    store.update()
    with store.open() as index, index.read_view() as view:
        yield view


def only(
    view: ReadView, settings: AnalyserSettings, detector: Analyser, **target: object
) -> Detection:
    (found,) = events(view, settings, detectors=[detector], **target).detections  # type: ignore[arg-type]
    return found


@pytest.fixture
def sized(repo: TestRepo, store: Store) -> Iterator[tuple[ReadView, str]]:
    for number in range(24):
        for side in range(number % 3 + 1):
            repo.write(f"src/s{side}.py", f"{number}\n" * (number % 5 + 2))
        repo.commit(f"small {number}")
    for number in range(30):
        repo.write(f"big/b{number}.py", f"{number}\n" * 40)
    big = repo.commit("big")
    for view in opened(store):
        yield view, big


def test_large_change_found_over_the_whole_history(sized: tuple[ReadView, str]) -> None:
    view, big = sized
    found = only(view, SMALL_BASELINE, Analyser.LARGE_CHANGE)
    assert found.ran
    assert found.found == 1
    (event,) = found.events
    assert (event.commit, event.rules) == (big, (Rule.LARGE_LINES, Rule.LARGE_FILES))
    assert event.time is EventTime.AUTHOR
    detail = event.detail
    assert isinstance(detail, LargeChangeDetail)
    assert detail.lines is not None
    assert detail.lines.value == 1200
    assert detail.files.value == 30
    for scale in (detail.lines, detail.files):
        assert scale.passed
        assert scale.score is not None and scale.score > 3.5
        assert scale.threshold is not None and scale.median < scale.threshold < scale.value
        assert scale.percentile == 100.0
    assert found.evidence.commits == (big,)


def test_large_change_limited_to_the_target(sized: tuple[ReadView, str]) -> None:
    view, big = sized
    assert only(view, SMALL_BASELINE, Analyser.LARGE_CHANGE, folder="src").found == 0
    assert [
        event.commit
        for event in only(view, SMALL_BASELINE, Analyser.LARGE_CHANGE, folder="big").events
    ] == [big]
    by_file = only(view, SMALL_BASELINE, Analyser.LARGE_CHANGE, path=PathKey("big/b3.py"))
    assert [event.commit for event in by_file.events] == [big]


def test_large_change_needs_enough_commits(sized: tuple[ReadView, str]) -> None:
    view, _ = sized
    found = only(view, SETTINGS, Analyser.LARGE_CHANGE)
    assert not found.ran
    assert found.events == ()
    assert Note(NoteKind.TOO_FEW_COMMITS, 25) in found.evidence.notes


def test_large_change_without_spread_uses_minimums(repo: TestRepo, store: Store) -> None:
    for number in range(24):
        repo.commit_file("src/s.py", f"{number}\n{number}\n")
    for number in range(25):
        repo.write(f"big/b{number}.py", f"{number}\n" * 10)
    big = repo.commit("big")
    for view in opened(store):
        found = only(view, SMALL_BASELINE, Analyser.LARGE_CHANGE)
        (event,) = found.events
        assert event.commit == big
        assert event.rules == (Rule.LARGE_LINES, Rule.LARGE_FILES)
        detail = event.detail
        assert isinstance(detail, LargeChangeDetail)
        assert detail.files.score is None and detail.files.threshold is None
        assert detail.files.minimum == 20
        kinds = {note.kind for note in found.evidence.notes}
        assert {NoteKind.NO_SPREAD_FILES, NoteKind.NO_SPREAD_LINES} <= kinds


def test_reverts_link_to_the_reverted_commit(repo: TestRepo, store: Store) -> None:
    repo.commit_file("src/r.py", "one\n")
    two = repo.commit_file("src/r.py", "two\n")
    repo.write("src/r.py", "one\n")
    back = repo.commit(f"Revert two\n\nThis reverts commit {two}.")
    lost = repo.commit_file("docs/n.md", "n\n", f"Revert old\n\nThis reverts commit {MISSING}.")
    for view in opened(store):
        found = only(view, SETTINGS, Analyser.REVERT)
        assert [event.commit for event in found.events] == [lost, back]
        newest, oldest = found.events
        assert oldest.rules == (Rule.REVERT_REFERENCE,)
        assert oldest.commits == (back, two)
        detail = oldest.detail
        assert isinstance(detail, RevertDetail)
        assert (detail.reverted, detail.visibility) == (two, Visibility.REACHABLE)
        assert detail.author_seconds is not None and detail.author_seconds < oldest.seconds
        missing = newest.detail
        assert isinstance(missing, RevertDetail)
        assert (missing.reverted, missing.visibility, missing.author_seconds) == (
            MISSING,
            None,
            None,
        )
        assert set(found.evidence.commits) == {back, two, lost, MISSING}
        assert [
            event.commit for event in only(view, SETTINGS, Analyser.REVERT, folder="docs").events
        ] == [lost]
        by_file = only(view, SETTINGS, Analyser.REVERT, path=PathKey("src/r.py"))
        assert [event.commit for event in by_file.events] == [back]


@pytest.fixture
def moved(repo: TestRepo, store: Store) -> Iterator[tuple[ReadView, dict[str, str]]]:
    for name in "abcdef":
        repo.write(f"core/{name}.py", f"core {name}\n" * 4)
    for number in range(10):
        repo.write(f"lib/x{number}.py", f"lib {number}\n" * 4)
    made = {"start": repo.commit("start")}
    for name, folder in (("a", "net"), ("b", "net"), ("c", "db"), ("d", "db"), ("e", "db")):
        (repo.path / folder).mkdir(exist_ok=True)
        repo.git("mv", f"core/{name}.py", f"{folder}/{name}.py")
    made["split"] = repo.commit("split core")
    for number in range(3):
        repo.git("mv", f"lib/x{number}.py", f"lib/y{number}.py")
    for number in range(3, 8):
        repo.write(f"lib/x{number}.py", f"changed {number}\n" * 4)
    made["shuffle"] = repo.commit("shuffle")
    for number in range(3):
        repo.git("mv", f"lib/y{number}.py", f"core/y{number}.py")
    for number in range(3, 10):
        repo.git("mv", f"lib/x{number}.py", f"core/x{number}.py")
    made["many"] = repo.commit("many")
    for view in opened(store):
        yield view, made


def test_restructures_found(moved: tuple[ReadView, dict[str, str]]) -> None:
    view, made = moved
    found = only(view, SETTINGS, Analyser.RESTRUCTURE)
    assert [(event.commit, event.rules) for event in found.events] == [
        (made["many"], (Rule.MANY_RENAMES,)),
        (made["split"], (Rule.MOSTLY_RENAMES,)),
    ]
    assert found.events[0].detail == RestructureDetail(10, 10, 1.0)
    assert found.events[1].detail == RestructureDetail(5, 5, 1.0)
    by_folder = only(view, SETTINGS, Analyser.RESTRUCTURE, folder="net")
    assert [event.commit for event in by_folder.events] == [made["split"]]


def test_module_split_needs_new_folders(moved: tuple[ReadView, dict[str, str]]) -> None:
    view, made = moved
    found = only(view, SETTINGS, Analyser.MODULE_SPLIT)
    (event,) = found.events
    assert event.commit == made["split"]
    assert event.rules == (Rule.SPLIT_FOLDER,)
    assert event.detail == ModuleSplitDetail("core", ("db", "net"), 5)
    assert only(view, SETTINGS, Analyser.MODULE_SPLIT, folder="lib").found == 0


def test_every_detector_runs_by_default(moved: tuple[ReadView, dict[str, str]]) -> None:
    view, _ = moved
    result = events(view, SETTINGS, limit=1)
    assert [item.detector for item in result.detections] == [
        Analyser.LARGE_CHANGE,
        Analyser.REVERT,
        Analyser.RESTRUCTURE,
        Analyser.MODULE_SPLIT,
    ]
    restructure = result.detections[2]
    assert (restructure.found, len(restructure.events)) == (2, 1)
    assert not result.leads
    assert result.lineage is None


def test_bad_requests_refused(moved: tuple[ReadView, dict[str, str]]) -> None:
    view, _ = moved
    with pytest.raises(ValueError, match="not both"):
        events(view, SETTINGS, path=PathKey("core/f.py"), folder="core")
    with pytest.raises(ValueError, match="not a detector"):
        events(view, SETTINGS, detectors=[Analyser.OWNERSHIP])
    with pytest.raises(ValueError, match="limit"):
        events(view, SETTINGS, limit=-1)
