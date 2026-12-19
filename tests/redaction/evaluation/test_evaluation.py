from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from git_repository_historian.redaction.models import (
    MARKER,
    RedactedPatchResult,
    RedactedText,
    SafeName,
)
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import TestRepo
from tests.redaction.evaluation import accuracy, history
from tests.redaction.evaluation.planted import FORMS, SEEDS, Part, generic_cases, leftovers
from tests.redaction.secrets import ALNUM, Planted, planted_secrets

PART = Part.DEVELOPMENT
FIRST_GENERIC_RATE = 0.688
MISSED_IN_NAMES = {"artifactory"}
NAME_SAFE = frozenset(ALNUM + "-_.")


def shown(value: object) -> Iterator[str]:
    if isinstance(value, (RedactedText, SafeName)):
        yield value.text
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from shown(item)
    elif dataclasses.is_dataclass(value):
        for item in dataclasses.fields(value):
            yield from shown(getattr(value, item.name))


def test_every_supported_token_and_key_is_removed() -> None:
    for scores in (accuracy.score_tokens(PART), accuracy.score_keys(PART)):
        assert {
            name: score.total - score.removed for name, score in scores.items()
        } == dict.fromkeys(scores, 0)


def test_tokens_are_removed_next_to_other_characters_except_known_gaps() -> None:
    scores = accuracy.score_places(PART)
    assert {name for name, score in scores.items() if score.removed < score.total} == (
        MISSED_IN_NAMES
    )


def test_generic_passwords_do_not_fall_below_the_first_measurement() -> None:
    found = accuracy.score_generic(generic_cases(PART)).supported
    assert found.removed / found.total >= FIRST_GENERIC_RATE


def test_harmless_lines_stay_within_the_limit() -> None:
    found = accuracy.score_harmless(PART).values()
    assert sum(kind["wrong"] for kind in found) <= sum(kind["lines"] for kind in found) / 1_000


def test_harmless_instructions_are_not_flagged() -> None:
    assert accuracy.score_instructions(PART)["harmless"]["flagged"] == 0


def test_the_unseen_part_differs_from_the_development_part() -> None:
    assert len(set(SEEDS.values())) == len(SEEDS)
    development, final = ({form.template for form in FORMS[part]} for part in Part)
    assert development.isdisjoint(final)
    repositories = [set(history.REPOSITORIES[part]) for part in Part]
    assert repositories[0].isdisjoint(repositories[1])


def test_a_remaining_fragment_is_counted_as_left_over() -> None:
    assert leftovers("abcdefgh", "x = ", "x = abcdef") == {"abcdef"}
    assert leftovers("abcdefgh", "x = ", f"x = {MARKER}") == set()


def test_reports_on_history_never_contain_a_removed_value(repo: TestRepo, tmp_path: Path) -> None:
    secrets = [item for item in planted_secrets(31) if item.detector in ("github", "keyword")]
    for number, item in enumerate(secrets):
        repo.commit_file(f"file{number}.txt", f"{item.text}\n", f"see {item.text}")
    (tmp_path / "copy.git").symlink_to(repo.path)
    report = history.measure_repository(tmp_path, "copy")
    text = json.dumps(report)
    assert report["commits"] == report["patches"] == len(secrets)
    assert len(report["findings"]) == len(secrets)
    assert not [item for item in secrets if item.secret in text]


def usable_in_names(item: Planted) -> bool:
    return (
        item.detector not in MISSED_IN_NAMES
        and item.text == item.secret
        and NAME_SAFE.issuperset(item.secret)
        and not item.secret.endswith(".")
    )


def test_planted_secrets_never_leave_the_wrapper(
    repo: TestRepo, opened: Callable[..., RedactingReader]
) -> None:
    items = planted_secrets(SEEDS[PART])
    commits: dict[str, Planted] = {}
    for number, item in enumerate(items):
        repo.write(f"src/f{number}.txt", f"before\n{item.text}\nafter\n")
        if usable_in_names(item):
            repo.write(f"data/{item.secret}.txt", "content\n")
        sha = repo.commit(f"Use this\n\n{item.text}\n")
        commits[sha] = item
        if usable_in_names(item):
            repo.git("branch", f"fix/{item.secret}")
        repo.git("tag", "-a", f"v{number}", "-m", f"tagged\n\n{item.text}")
    reader = opened()
    snapshot = reader.snapshot()
    refs = "\n".join([*shown(snapshot), *shown(reader.refs(snapshot))])
    with reader.commits(snapshot) as stream:
        read = {commit.sha: "\n".join(shown(commit)) for commit in stream}
    assert read.keys() == commits.keys()
    visible = "\n".join(item.text.replace(item.secret, "\n") for item in items)
    for item in items:
        assert not leftovers(item.secret, visible, refs), (item.detector, item.label)
    for sha, item in commits.items():
        patch = reader.patch(snapshot, sha)
        assert isinstance(patch, RedactedPatchResult)
        surroundings = item.text.replace(item.secret, "\n")
        for text in (read[sha], "\n".join(shown(patch))):
            assert MARKER in text
            assert not leftovers(item.secret, surroundings, text), (item.detector, item.label)


@pytest.mark.parametrize("value", ["hunter22", "Ab-12", "x" * 90])
def test_shape_hides_the_value(value: str) -> None:
    assert value not in history.shape(value) or set(value) <= {"a", "A", "9", "-"}
