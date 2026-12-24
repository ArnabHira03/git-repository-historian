from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.answerer.models import (
    Answer,
    CitationResult,
    Citations,
    CitationStatus,
    CommitCheck,
    Quote,
    QuoteCheck,
    Writing,
)
from git_repository_historian.citation_checker import check as module
from git_repository_historian.citation_checker.check import CHECK_SECONDS
from git_repository_historian.citation_checker.compare import (
    GAP_REASONS,
    NO_RESULT,
    NOT_REDACTED,
)
from git_repository_historian.citation_checker.remove import REBUILD
from git_repository_historian.command_common import plain
from git_repository_historian.models import GapCause, Reachability
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.reader.limits import Limits
from git_repository_historian.redaction.errors import (
    KeyMissingError,
    RedactedReadError,
    RedactionError,
    SettingsError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.models import (
    MARKER,
    SEAL,
    WithholdReason,
)
from git_repository_historian.retriever.models import Retrieval
from git_repository_historian.retriever.retrieve import retrieve
from tests.answerer.conftest import Ask
from tests.citation_checker.conftest import (
    Check,
    Opened,
    answered,
    reply,
    with_commit,
    with_id,
)
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store
from tests.test_local_patches import damage
from tests.test_partial_clones import KINDS, build_source, clone

WHY = "Why does engine.py exist?"
ABSENT = "1" * 40
VERIFIED = CitationResult.VERIFIED
REDACTED = CitationResult.VERIFIED_WITH_REDACTIONS
MISSING = CitationResult.MISSING
DIFFERENT = CitationResult.DIFFERENT
UNCHECKED = CitationResult.UNCHECKED
FULL = reply(
    {"It was added.": ["C1"], "It was tuned.": ["C1", "C2"], "It was slow.": ["C3"]},
    ["C1.2", "C2.2"],
    {"Load was high.": ["C2", "C3"]},
)


@pytest.fixture
def commits(repo: TestRepo) -> list[str]:
    messages = (
        "Add the engine\n\nIt exists because of\nheavy load.",
        "Tune the engine\n\nThe old value was too slow.",
        "Tune it again",
    )
    return [
        repo.commit_file("engine.py", f"x = {number}\n", message)
        for number, message in enumerate(messages)
    ]


@pytest.fixture
def found(commits: list[str], ask: Ask) -> Retrieval:
    return ask(WHY)


@pytest.fixture
def given(found: Retrieval) -> Answer:
    result = answered(found, FULL)
    assert [commit.label for commit in result.commits] == ["C1", "C2", "C3"]
    return result


def results(checked: Answer) -> list[CitationResult]:
    return [item.result for item in checked.citations.commits]


def quotes(checked: Answer) -> list[CitationResult]:
    return [item.result for item in checked.citations.quotes]


def labels(checked: Answer) -> list[tuple[str, bool]]:
    return [(commit.label, commit.cited) for commit in checked.commits]


def test_everything_matches(
    given: Answer, found: Retrieval, check: Check, commits: list[str]
) -> None:
    checked = check(given, found)
    assert checked.citations == Citations(
        CitationStatus.CHECKED,
        tuple(CommitCheck(sha, VERIFIED, Reachability.REACHABLE) for sha in commits),
        (QuoteCheck(commits[0], 2, VERIFIED), QuoteCheck(commits[1], 2, VERIFIED)),
    )
    assert replace(checked, citations=Citations()) == given


def test_no_quotes(found: Retrieval, check: Check) -> None:
    checked = check(answered(found, reply({"It was added.": ["C1"]})), found)
    assert (results(checked), quotes(checked)) == ([VERIFIED], [])
    assert checked.citations.status is CitationStatus.CHECKED


def test_only_key_commits(found: Retrieval, check: Check) -> None:
    given = answered(found, None)
    assert given.writing is Writing.NO_MODEL
    checked = check(given, found)
    assert results(checked) == [VERIFIED] * 3
    assert checked.commits == given.commits
    assert checked.notes == given.notes


@pytest.mark.parametrize("question", ["Why does engin.py exist?", "Who has the most history?"])
def test_nothing_listed_leaves_git_closed(
    commits: list[str], ask: Ask, check: Check, opened: Opened, question: str
) -> None:
    found = ask(question)
    given = answered(found, None)
    assert check(given, found) is given
    assert opened.count == 0


def test_statements_without_commits_leave_git_closed(
    commits: list[str], ask: Ask, check: Check, opened: Opened
) -> None:
    found = ask("Who owns engine.py?")
    given = answered(found, None)
    assert given.sections and not given.commits
    assert check(given, found) is given
    assert opened.count == 0


def test_each_commit_is_asked_for_once_within_the_time(
    given: Answer, found: Retrieval, check: Check, opened: Opened, commits: list[str]
) -> None:
    check(given, found, clock=lambda: 5.0)
    assert (opened.count, opened.asked, opened.seconds) == (1, [tuple(commits)], [CHECK_SECONDS])


def test_no_new_key_is_made(given: Answer, found: Retrieval, check: Check, store: Store) -> None:
    check(given, found)
    assert store.repository_keys == [found.repository_id]


@pytest.mark.parametrize(
    "text",
    [
        "It exists because of\nheavy load",
        "It exists because of\nheavy loaf.",
        "it exists because of\nheavy load.",
        "It exists because of heavy load.",
        "It exists  because of\nheavy load.",
        "It exists because of\nheavy load. ",
        "",
    ],
)
def test_an_altered_quote_is_removed_alone(
    given: Answer, found: Retrieval, check: Check, text: str
) -> None:
    altered = replace(given, reasons=(replace(given.reasons[0], text=text), given.reasons[1]))
    checked = check(altered, found)
    assert quotes(checked) == [DIFFERENT, VERIFIED]
    assert results(checked) == [VERIFIED] * 3
    assert checked.reasons == given.reasons[1:]
    assert (checked.facts, checked.inferences) == (given.facts, given.inferences)
    assert labels(checked) == labels(given)
    assert checked.citations.removed == 1
    assert checked.citations.status is CitationStatus.CHECKED
    assert checked.notes == ("1 quote removed: the text differs in Git.", REBUILD)


@pytest.mark.parametrize("number", [-1, 0, 1, 3, 99])
def test_the_right_text_at_the_wrong_number(
    given: Answer, found: Retrieval, check: Check, number: int
) -> None:
    altered = replace(given, reasons=(replace(given.reasons[0], number=number),))
    checked = check(altered, found)
    assert quotes(checked) == [DIFFERENT]
    assert checked.reasons == ()


def test_the_same_quote_in_two_commits(repo: TestRepo, ask: Ask, check: Check) -> None:
    for number in range(2):
        repo.commit_file("engine.py", f"{number}\n", f"Step {number}\n\nIt was too slow.")
    found = ask(WHY)
    given = answered(found, reply(reasons=["C1.2", "C2.2"]))
    assert quotes(check(given, found)) == [VERIFIED, VERIFIED]
    altered = replace(given, reasons=(given.reasons[0], replace(given.reasons[1], number=1)))
    checked = check(altered, found)
    assert quotes(checked) == [VERIFIED, DIFFERENT]
    assert checked.reasons == given.reasons[:1]
    assert labels(checked) == [("C1", True), ("C2", False)]


def test_other_languages_and_lists(repo: TestRepo, ask: Ask, check: Check) -> None:
    message = "Добавить движок\n\nこれは速い。とても速い。\n\n- First point\n  goes on\n- Second"
    repo.commit_file("engine.py", "x\n", message)
    found = ask(WHY)
    given = answered(found, reply(reasons=["C1.1", "C1.2", "C1.3", "C1.4", "C1.5"]))
    assert "\n" in given.reasons[3].text
    checked = check(given, found)
    assert quotes(checked) == [VERIFIED] * 5
    assert checked.reasons == given.reasons


def test_a_commit_git_does_not_have(given: Answer, found: Retrieval, check: Check) -> None:
    checked = check(with_id(given, "C2", ABSENT), found)
    assert results(checked) == [VERIFIED, MISSING, VERIFIED]
    assert quotes(checked) == [VERIFIED, MISSING]
    assert labels(checked) == [("C1", True), ("C3", True)]
    assert [claim.text for claim in checked.facts] == ["It was added.", "It was slow."]
    assert (len(checked.reasons), checked.inferences) == (1, ())
    assert checked.citations.removed == 3
    assert checked.citations.commits[1] == CommitCheck(ABSENT, MISSING)
    assert checked.notes == (
        "1 commit removed: not found as a commit in Git.",
        "3 statements removed for citing a removed commit.",
        REBUILD,
    )


def test_an_object_that_is_not_a_commit(
    repo: TestRepo, given: Answer, found: Retrieval, check: Check
) -> None:
    tree = repo.git("rev-parse", "HEAD^{tree}")
    checked = check(with_id(given, "C2", tree), found)
    assert results(checked) == [VERIFIED, MISSING, VERIFIED]


@pytest.mark.parametrize(
    "change",
    [
        lambda commit: {"date": commit.date + timedelta(days=1)},
        lambda commit: {"subject": commit.subject + "!"},
        lambda commit: {"subject": ""},
        lambda commit: {"subject": MARKER},
    ],
)
def test_a_different_date_or_subject(
    given: Answer, found: Retrieval, check: Check, change: Callable[[Any], dict[str, Any]]
) -> None:
    checked = check(with_commit(given, "C1", **change(given.commits[0])), found)
    assert results(checked) == [DIFFERENT, VERIFIED, VERIFIED]
    assert quotes(checked) == [DIFFERENT, VERIFIED]
    assert labels(checked) == [("C2", True), ("C3", True)]
    assert checked.citations.removed == 3
    assert "1 commit removed: the date or subject differs in Git." in checked.notes


def test_the_date_is_the_authors_own_day(
    repo: TestRepo, ask: Ask, check: Check, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.write("engine.py", "x\n")
    repo.git("add", "-A")
    monkeypatch.setitem(repo.env, "GIT_AUTHOR_DATE", "1700000000 +1400")
    repo.git("commit", "-q", "-m", "Late work")
    found = ask(WHY)
    given = answered(found, None)
    assert given.commits[0].date.isoformat() == "2023-11-15"
    assert results(check(given, found)) == [VERIFIED]
    elsewhere = with_commit(given, "C1", date=given.commits[0].date - timedelta(days=1))
    assert results(check(elsewhere, found)) == [DIFFERENT]


def test_an_empty_subject_matches(repo: TestRepo, ask: Ask, check: Check) -> None:
    repo.write("engine.py", "x\n")
    repo.git("add", "-A")
    repo.git("commit", "-q", "--allow-empty-message", "-m", "")
    found = ask(WHY)
    given = answered(found, None)
    assert [commit.subject for commit in given.commits] == [""]
    assert results(check(given, found)) == [VERIFIED]


def test_a_commit_whose_only_claim_was_removed_stays_listed(found: Retrieval, check: Check) -> None:
    given = answered(found, reply({"Both.": ["C1", "C2"], "Second.": ["C2"]}))
    checked = check(with_id(given, "C1", ABSENT), found)
    assert labels(checked) == [("C2", True)]
    given = answered(found, reply({"Both.": ["C1", "C2"]}))
    checked = check(with_id(given, "C1", ABSENT), found)
    assert labels(checked) == [("C2", False)]
    assert checked.facts == ()
    assert "Nothing the model wrote is left after the check." in checked.notes


def test_everything_removed(found: Retrieval, check: Check) -> None:
    given = answered(found, reply({"It was added.": ["C1"]}, ["C1.2"]))
    checked = check(with_id(given, "C1", ABSENT), found)
    assert (checked.commits, checked.facts, checked.reasons) == ((), (), ())
    assert checked.citations.status is CitationStatus.CHECKED
    assert checked.citations.removed == 2
    assert not checked.no_reason_found
    assert any("cannot tell whether a reason was recorded" in note for note in checked.notes)


def test_no_word_about_reasons_when_one_is_left_or_none_was_given(
    given: Answer, found: Retrieval, check: Check
) -> None:
    fewer = replace(given, reasons=(replace(given.reasons[0], text="Other."), given.reasons[1]))
    none = answered(found, reply({"It was added.": ["C1"], "It changed.": ["C2"]}))
    for altered in (fewer, with_id(none, "C1", ABSENT)):
        assert not any("cannot tell" in note for note in check(altered, found).notes)


def test_sections_lose_only_what_cites_a_removed_commit(
    repo: TestRepo, ask: Ask, check: Check
) -> None:
    for number in range(4):
        repo.write("a.py", f"a{number}\n")
        repo.commit_file("b.py", f"b{number}\n", f"Both {number}")
    found = ask("Who owns a.py and what changes together with it?")
    given = answered(found, None)
    before = [claim for section in given.sections for claim in section.statements]
    citing = [claim for claim in before if claim.commits]
    assert len(citing) == 1 and len(before) > 2
    checked = check(with_id(given, "C1", ABSENT), found)
    after = [claim for section in checked.sections for claim in section.statements]
    assert after == [claim for claim in before if not claim.commits]
    assert [section.intent for section in checked.sections] == [
        section.intent for section in given.sections
    ]
    assert labels(checked) == [("C2", False)]
    assert checked.citations.removed == 1


def test_earlier_notes_and_counts_stay(given: Answer, found: Retrieval, check: Check) -> None:
    noted = replace(given, notes=("Earlier.",), removed=4, retried=True)
    checked = check(with_id(noted, "C3", ABSENT), found)
    assert checked.notes[0] == "Earlier."
    assert (checked.removed, checked.retried) == (4, True)


def test_removed_text_is_nowhere_in_the_result(
    given: Answer, found: Retrieval, check: Check
) -> None:
    altered = replace(
        with_commit(given, "C3", subject="Invented subject"),
        reasons=(replace(given.reasons[0], text="Invented quote."),),
    )
    checked = check(altered, found)
    shown = json.dumps(plain(checked)) + repr(checked)
    assert "Invented" not in shown and "It was slow." not in shown


def test_hidden_content_is_reported(repo: TestRepo, ask: Ask, check: Check) -> None:
    message = f"Add {token('S')}\n\nIt uses {token('Q')} for now.\n\nIt was slow."
    repo.commit_file("engine.py", "x\n", message)
    found = ask(WHY)
    given = answered(found, reply(reasons=["C1.2", "C1.3"]))
    checked = check(given, found)
    assert (results(checked), quotes(checked)) == ([REDACTED], [REDACTED, VERIFIED])
    assert checked.reasons == given.reasons
    assert checked.notes == ("2 matches with removed content: only the visible text was compared.",)


def new_rule(store: Store, pattern: str) -> None:
    folder = store.options.settings_folder
    assert folder is not None
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = folder / "redaction.toml"
    saved.write_text(f'[[patterns]]\nname = "own"\npattern = "{pattern}"\n')
    saved.chmod(0o600)


def test_changed_rules_that_hide_nothing_here(
    given: Answer, found: Retrieval, check: Check, opened: Opened
) -> None:
    opened.version = "local-other"
    checked = check(given, found)
    assert checked.citations.rules_changed
    assert (results(checked), quotes(checked)) == ([VERIFIED] * 3, [VERIFIED] * 2)
    assert checked.reasons == given.reasons
    [note] = checked.notes
    assert "The redaction rules changed" in note and "Ask again" in note


def test_changed_rules_hide_a_quote_and_refresh_a_subject(
    given: Answer, found: Retrieval, check: Check, store: Store
) -> None:
    new_rule(store, "heavy load|again")
    checked = check(given, found)
    assert checked.citations.rules_changed
    assert results(checked) == [VERIFIED] * 3
    assert quotes(checked) == [DIFFERENT, VERIFIED]
    assert [commit.subject for commit in checked.commits] == [
        "Add the engine",
        "Tune the engine",
        f"Tune it {MARKER}",
    ]
    assert checked.reasons == given.reasons[1:]
    assert "heavy" not in json.dumps(plain(checked))
    assert "Quotes hidden, because they do not match under the new rules: 1." in checked.notes
    assert REBUILD not in checked.notes


def test_changed_rules_do_not_excuse_a_missing_commit_or_another_date(
    given: Answer, found: Retrieval, check: Check, opened: Opened
) -> None:
    opened.version = "local-other"
    altered = with_commit(with_id(given, "C2", ABSENT), "C3", date=given.commits[2].date.min)
    checked = check(altered, found)
    assert results(checked) == [VERIFIED, MISSING, DIFFERENT]
    assert REBUILD in checked.notes


def assert_all_kept(checked: Answer, given: Answer) -> None:
    assert checked.citations.status is CitationStatus.NOT_CHECKED
    assert set(results(checked)) == {UNCHECKED} and set(quotes(checked)) == {UNCHECKED}
    assert checked.citations.removed == 0
    kept = replace(checked, citations=Citations(), notes=given.notes)
    assert kept == given


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        *(
            (RedactedReadError(kind, operation="chosen commits"), RedactedReadError(kind).args[0])
            for kind in FailureClass
        ),
        (KeyMissingError(), "the fingerprint key for this repository is missing"),
        (UnexpectedFailureError("ValueError"), "failed unexpectedly: ValueError"),
        (SettingsError("a setting is wrong"), "a setting is wrong"),
        (RedactionError(), module.UNEXPECTED),
        (OSError("/secret/path"), module.UNEXPECTED),
        (ValueError("secret"), module.UNEXPECTED),
    ],
)
def test_a_failed_reading_keeps_everything(
    given: Answer,
    found: Retrieval,
    check: Check,
    opened: Opened,
    failure: Exception,
    reason: str,
) -> None:
    opened.failure = failure
    checked = check(given, found)
    assert_all_kept(checked, given)
    [note] = checked.notes
    assert note.startswith("3 commits not checked against Git: ")
    assert reason in note and "secret" not in note


def test_a_missing_key(given: Answer, found: Retrieval, check: Check, store: Store) -> None:
    (store.keys / found.repository_id).unlink()
    checked = check(given, found)
    assert_all_kept(checked, given)
    assert "the fingerprint key for this repository is missing" in checked.notes[0]
    assert store.repository_keys == []


def test_a_repository_that_is_gone(
    given: Answer, found: Retrieval, check: Check, repo: TestRepo, tmp_path: Path
) -> None:
    (repo.path / ".git").rename(tmp_path / "moved")
    assert_all_kept(check(given, found), given)


def test_a_damaged_commit_stays_and_is_marked(
    given: Answer, found: Retrieval, check: Check, repo: TestRepo, commits: list[str]
) -> None:
    damage(repo, commits[1], b"not a git object")
    checked = check(given, found)
    assert results(checked) == [VERIFIED, UNCHECKED, VERIFIED]
    assert quotes(checked) == [VERIFIED, UNCHECKED]
    assert checked.citations.status is CitationStatus.PARTLY_CHECKED
    assert labels(checked) == labels(given)
    assert checked.reasons == given.reasons
    reason = GAP_REASONS[GapCause.DAMAGED_OBJECT]
    assert f"1 commit not checked against Git: {reason}." in checked.notes


def test_time_used_up_while_opening(
    given: Answer, found: Retrieval, check: Check, opened: Opened
) -> None:
    ticks = iter([0.0, CHECK_SECONDS + 5])
    checked = check(given, found, clock=lambda: next(ticks))
    assert opened.seconds == [0.0]
    assert_all_kept(checked, given)
    assert GAP_REASONS[GapCause.LIMIT_REACHED] in checked.notes[0]


def test_a_commit_without_a_result(
    given: Answer, found: Retrieval, check: Check, opened: Opened
) -> None:
    opened.change = lambda read: read[1:]
    checked = check(given, found)
    assert results(checked) == [UNCHECKED, VERIFIED, VERIFIED]
    assert f"1 commit not checked against Git: {NO_RESULT}." in checked.notes


def test_a_failed_redaction_is_unchecked_but_the_date_still_counts(
    given: Answer, found: Retrieval, check: Check, opened: Opened
) -> None:
    def withheld(read: Any) -> Any:
        first = read[0]
        message = replace(
            first.text.message, seal=SEAL, text=MARKER, withheld=WithholdReason.TIME_LIMIT
        )
        text = replace(first.text, seal=SEAL, message=message)
        return (replace(first, seal=SEAL, text=text), *read[1:])

    opened.change = withheld
    checked = check(given, found)
    assert results(checked) == [UNCHECKED, VERIFIED, VERIFIED]
    assert quotes(checked) == [UNCHECKED, VERIFIED]
    assert f"1 commit not checked against Git: {NOT_REDACTED}." in checked.notes
    other = with_commit(given, "C1", date=given.commits[0].date.min)
    assert results(check(other, found)) == [DIFFERENT, VERIFIED, VERIFIED]


@pytest.mark.parametrize("stage", ["open", "read"])
def test_an_interruption_is_not_swallowed(
    given: Answer,
    found: Retrieval,
    check: Check,
    opened: Opened,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    def stopped(*_: Any) -> Any:
        raise KeyboardInterrupt

    if stage == "open":
        monkeypatch.setattr(module, "open_commits", stopped)
    opened.failure = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        check(given, found)


def test_unreachable_commits_pass_with_a_note(
    given: Answer, found: Retrieval, check: Check, repo: TestRepo, commits: list[str]
) -> None:
    repo.git("reset", "-q", "--hard", commits[0])
    checked = check(given, found)
    assert results(checked) == [VERIFIED] * 3
    assert [item.reachability for item in checked.citations.commits] == [
        Reachability.REACHABLE,
        Reachability.UNREACHABLE,
        Reachability.UNREACHABLE,
    ]
    assert checked.commits == given.commits
    assert checked.notes == (
        "Not reached by any branch or tag: C2, C3. Git may delete such commits later.",
    )


def test_a_shown_failure_is_refused(given: Answer) -> None:
    first = given.commits[0].sha
    with pytest.raises(ValueError, match="failed the check"):
        replace(given, citations=Citations(commits=(CommitCheck(first, MISSING),)))
    with pytest.raises(ValueError, match="failed the check"):
        replace(given, citations=Citations(quotes=(QuoteCheck(first, 2, DIFFERENT),)))
    replace(given, citations=Citations(quotes=(QuoteCheck(first, 1, DIFFERENT),)))
    twice = (QuoteCheck(first, 2, DIFFERENT), QuoteCheck(first, 2, VERIFIED))
    assert replace(given, citations=Citations(quotes=twice)).reasons == given.reasons
    both = (*given.reasons, replace(given.reasons[0], text="Other."))
    with pytest.raises(ValueError, match="failed the check"):
        replace(given, reasons=both, citations=Citations(quotes=twice))


def test_a_message_cut_by_the_reader(repo: TestRepo, store: Store) -> None:
    message = "Add it\n\nThe first part is whole.\n\nThe last part is cut off."
    repo.commit_file("engine.py", "x\n", message)
    options = replace(store.options, limits=Limits(message_bytes=len(message) - 6))
    found = retrieve(repo.path, WHY, options=options)
    given = answered(found, reply(reasons=["C1.1", "C1.2"]))
    checked = module.check_citations(given, found, repo.path, options)
    assert quotes(checked) == [VERIFIED, VERIFIED]
    cut = replace(given, reasons=(Quote("The last part is cu", given.commits[0].sha, 3),))
    assert quotes(module.check_citations(cut, found, repo.path, options)) == [DIFFERENT]


def test_an_absent_commit_in_a_partial_clone_is_kept(
    repo: TestRepo, tmp_path: Path, store: Store
) -> None:
    build_source(repo)
    copy = clone(repo, tmp_path / "copy", *KINDS["blobless"][0])
    found = retrieve(copy.path, "Why does c.txt exist?", options=store.options)
    given = answered(found, None)
    assert given.commits
    altered = with_id(given, "C1", ABSENT)
    checked = module.check_citations(altered, found, copy.path, store.options)
    assert results(checked) == [UNCHECKED, *[VERIFIED] * (len(given.commits) - 1)]
    assert checked.commits == altered.commits
    assert any(GAP_REASONS[GapCause.MISSING_OBJECT] in note for note in checked.notes)
