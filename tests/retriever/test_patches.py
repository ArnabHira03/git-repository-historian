from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.retriever import patches
from git_repository_historian.retriever.models import (
    EvidenceItem,
    KeptPatch,
    Lead,
    Move,
    Verification,
)
from git_repository_historian.retriever.patches import (
    Focus,
    GitPatches,
    PatchRead,
    focus,
    open_patches,
    refine,
    verify,
)
from git_repository_historian.retriever.questions import prepare
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.signals import gather
from git_repository_historian.retriever.targets import resolve
from git_repository_historian.store.models import PathKey, StoredCommit
from tests.conftest import TestRepo
from tests.redaction.keys import pem
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store, all_commits

BODY = "".join(f"line {number}\n" for number in range(30))


class Checked:
    def __init__(self, store: Store, question: str) -> None:
        chosen, analysers = RetrieverSettings(), AnalyserSettings()
        plan = prepare(question)
        with store.open() as index:
            self.repository_id = index.repository_id
            self.commits: dict[str, StoredCommit] = all_commits(index)
            with index.read_view() as view:
                found = resolve(view, plan, chosen)
                gathered = gather(view, plan, found, chosen, analysers)
                targets = [item.target for item in found.searched]
                self.focus: Focus = focus(view, plan, targets, gathered.findings, analysers)
        self.source: GitPatches = open_patches(store.repo.path, self.repository_id, store.options)

    def item(self, commit: str, **values: Any) -> EvidenceItem:
        given: dict[str, Any] = {"required": False, **values}
        return EvidenceItem(self.commits[commit], (), {}, 0.0, **given)

    def look(self, commit: str, **values: Any) -> EvidenceItem | Lead:
        (read,) = self.source.read([commit])
        return verify(self.item(commit, **values), read, self.focus)

    def verified(self, commit: str, **values: Any) -> tuple[Move | None, KeptPatch]:
        found = self.look(commit, **values)
        assert isinstance(found, EvidenceItem) and found.patch is not None
        return found.move, found.patch


Check = Callable[[str], Checked]


@pytest.fixture
def check(store: Store) -> Check:
    return lambda question: Checked(store, question)


def kept(patch: KeptPatch) -> list[str | None]:
    sides = [item.change.new_path or item.change.old_path for item in patch.files]
    return [None if side is None else side.text for side in sides]


def remove_object(repo: TestRepo, object_id: str) -> None:
    (repo.path / ".git" / "objects" / object_id[:2] / object_id[2:]).unlink()


def test_changed_lines_with_the_name_move_up(repo: TestRepo, check: Check) -> None:
    repo.write("other.py", "x = 1\n")
    repo.write("third.py", "y = 1\n")
    first = repo.commit_file("engine.py", BODY, "Start")
    context = repo.commit_file("engine.py", BODY + "tail\n", "Plain")
    repo.write("other.py", "x = 1\nimport engine\n")
    uses = repo.commit_file("third.py", "y = 2\n", "Use it")
    found = check("Why does engine.py exist?")
    assert found.verified(first)[0] is Move.SAME
    move, patch = found.verified(context)
    assert (move, kept(patch), patch.other_files) == (Move.SAME, ["engine.py"], 0)
    move, patch = found.verified(uses)
    assert (move, kept(patch), patch.other_files) == (Move.UP, ["other.py"], 1)
    assert [line.content.text for line in patch.files[0].hunks[0].lines][-1] == "import engine"


def test_context_lines_do_not_count(repo: TestRepo, check: Check) -> None:
    repo.commit_file("a.py", "max_retries = 1\nx = 1\n", "Start")
    near = repo.commit_file("a.py", "max_retries = 1\nx = 2\n", "Near")
    found = check("Why does max_retries exist?")
    move, patch = found.verified(near)
    assert (move, kept(patch), patch.other_files) == (Move.SAME, [], 1)


@pytest.mark.parametrize(
    ("line", "expected", "shown"),
    [
        ("max_retries = 1", Move.UP, True),
        ("maxRetries: 1", Move.UP, True),
        ("MAX-RETRIES 1", Move.UP, True),
        ("max_retries_total = 1", Move.UP, True),
        ("max_retriesX = 1", Move.SAME, True),
        ("climax_retries = 1", Move.SAME, False),
        ("max = 1", Move.SAME, False),
    ],
)
def test_spellings_of_a_name(
    repo: TestRepo, check: Check, line: str, expected: Move, shown: bool
) -> None:
    repo.commit_file("a.py", "max_retries = 1\n", "Start")
    commit = repo.commit_file("b.py", f"{line}\n", "Add")
    move, patch = check("Why does max_retries exist?").verified(commit)
    assert (move, bool(patch.files)) == (expected, shown)


def test_a_topic_needs_every_word_in_one_file(repo: TestRepo, check: Check) -> None:
    both = repo.commit_file("a.py", "proxy = 1\nbypassed = 2\n", "Start")
    one = repo.commit_file("b.py", "proxies = 1\n", "One")
    repo.write("c.py", "proxy\n")
    apart = repo.commit_file("d.py", "bypass\n", "Apart")
    found = check("Why is there a proxy bypass?")
    assert found.verified(both)[0] is Move.UP
    move, patch = found.verified(one)
    assert (move, kept(patch)) == (Move.SAME, ["b.py"])
    move, patch = found.verified(apart)
    assert (move, kept(patch)) == (Move.SAME, ["c.py", "d.py"])


def test_whitespace_renames_and_noise_move_down(repo: TestRepo, check: Check) -> None:
    repo.write("engine.py", "def engine():\n  return 1\n")
    repo.commit_file("lib.py", BODY, "Start")
    spaces = repo.commit_file("engine.py", "def  engine():\n    return 1\n\n", "Format")
    ending = repo.commit_file("engine.py", "def  engine():\n    return 1\n\n#", "End")
    repo.git("mv", "lib.py", "core.py")
    moved = repo.commit("Rename")
    noise = repo.commit_file("package-lock.json", "engine\n", "Lock")
    repo.write("package-lock.json", "engine 2\n")
    repo.git("mv", "core.py", "base.py")
    mixed = repo.commit_file("engine.py", "def engine():\n  return 1\n#", "Mixed")
    repo.write("package-lock.json", "engine 3\n")
    real = repo.commit_file("base.py", BODY + "more\n", "Real")
    found = check("Why does engine.py exist?")
    for commit in (spaces, moved, noise, mixed):
        assert found.verified(commit)[0] is Move.DOWN, commit
        assert found.verified(commit, required=True)[0] is Move.SAME
    assert found.verified(ending)[0] is Move.SAME
    assert found.verified(real)[0] is Move.SAME
    assert kept(found.verified(noise)[1]) == []


def test_other_quiet_changes_stay(repo: TestRepo, check: Check) -> None:
    repo.commit_file("engine.py", BODY, "Start")
    empty = repo.commit_file("empty.py", "", "Empty file")
    (repo.path / "engine.py").chmod(0o755)
    mode = repo.commit("Mode")
    binary = repo.commit_file("logo.bin", b"\0\1\2", "Binary")
    repo.git("commit", "-q", "--allow-empty", "-m", "Nothing")
    nothing = repo.rev()
    found = check("Why does engine.py exist?")
    for commit in (empty, mode, binary, nothing):
        assert found.verified(commit)[0] is Move.SAME, commit


def test_a_renamed_target_keeps_its_older_hunks(repo: TestRepo, check: Check) -> None:
    first = repo.commit_file("old.py", BODY, "Start")
    repo.git("mv", "old.py", "engine.py")
    moved = repo.commit("Rename")
    found = check("Why does engine.py exist?")
    assert kept(found.verified(first)[1]) == ["old.py"]
    assert found.verified(moved, required=True)[0] is Move.SAME
    assert found.focus.files == {PathKey("old.py"), PathKey("engine.py")}


def test_a_folder_keeps_the_files_inside(repo: TestRepo, check: Check) -> None:
    repo.write("src/net/a.py", "one\n")
    repo.write("src/network.py", "two\n")
    first = repo.commit_file("src/net/deep/b.py", "three\n", "Start")
    found = check("Why does src/net/ exist?")
    move, patch = found.verified(first)
    assert (move, patch.other_files) == (Move.SAME, 1)
    assert kept(patch) == ["src/net/a.py", "src/net/deep/b.py"]


def test_a_package_file_is_named_by_its_folder(repo: TestRepo, check: Check) -> None:
    repo.commit_file("pool/__init__.py", "x = 1\n", "Start")
    unrelated = repo.commit_file("a.py", "def __init__(self): ...\n", "Class")
    uses = repo.commit_file("b.py", "import pool\n", "Use")
    found = check("Why does pool/__init__.py exist?")
    assert found.verified(unrelated)[0] is Move.SAME
    assert found.verified(uses)[0] is Move.UP


def test_merges_are_verified_against_the_first_parent(repo: TestRepo, check: Check) -> None:
    repo.commit_file("a.py", "x\n", "Start")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b.py", "import engine\n", "Side")
    repo.git("checkout", "-q", "main")
    last = repo.commit_file("engine.py", "y\n", "Main")
    merge = repo.merge("side")
    found = check("Why does engine.py exist?")
    assert [read.commit for read in found.source.read([last, merge, side])] == [last, merge, side]
    move, patch = found.verified(merge)
    assert (move, kept(patch), patch.other_files) == (Move.UP, ["b.py"], 0)


def test_missing_and_damaged_commits(repo: TestRepo, check: Check) -> None:
    repo.commit_file("engine.py", "a\n", "Start")
    tree_gone = repo.commit_file("b.py", "b\n", "Tree")
    after = repo.commit_file("c.py", "c\n", "After")
    gone = repo.commit_file("d.py", "d\n", "Gone")
    last = repo.commit_file("engine.py", "e\n", "Last")
    found = check("Why does engine.py exist?")
    remove_object(repo, repo.rev(f"{tree_gone}^{{tree}}"))
    remove_object(repo, gone)
    lead = found.look(gone)
    assert isinstance(lead, Lead) and lead.missing_from_git
    assert lead.stored.commit.sha == gone
    for commit in (tree_gone, after, last):
        item = found.look(commit)
        assert isinstance(item, EvidenceItem)
        assert item.verification is Verification.UNREADABLE
        assert item.unreadable == "missing_object"
        assert (item.move, item.patch) == (Move.SAME, None)


def test_missing_content_is_verified_but_incomplete(repo: TestRepo, check: Check) -> None:
    repo.commit_file("engine.py", "a\n", "Start")
    commit = repo.commit_file("b.py", "b\n", "Content")
    found = check("Why does engine.py exist?")
    assert found.verified(commit)[1].complete
    remove_object(repo, repo.rev(f"{commit}:b.py"))
    move, patch = found.verified(commit)
    assert (move, patch.complete) == (Move.SAME, False)


def test_a_merge_that_fails_alone(repo: TestRepo, check: Check, monkeypatch: Any) -> None:
    repo.commit_file("engine.py", "x\n", "Start")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("b.py", "b\n", "Side")
    repo.git("checkout", "-q", "main")
    repo.commit_file("c.py", "c\n", "Main")
    merge = repo.merge("side")
    found = check("Why does engine.py exist?")

    def failing(kind: FailureClass) -> Callable[..., None]:
        def patch(*_: Any, **__: Any) -> None:
            raise RedactedReadError(kind)

        return patch

    monkeypatch.setattr(patches.RedactingReader, "patch", failing(FailureClass.LIMIT))
    item = found.look(merge)
    assert isinstance(item, EvidenceItem) and item.unreadable == "limit_reached"
    monkeypatch.setattr(patches.RedactingReader, "patch", failing(FailureClass.CANCELLED))
    with pytest.raises(RedactedReadError):
        found.look(merge)


def test_secrets_stay_hidden_and_never_look_like_whitespace(repo: TestRepo, check: Check) -> None:
    old, new, name = token("A"), token("B"), token("N")
    repo.write("id_rsa", pem("RSA PRIVATE KEY"))
    first = repo.commit_file("engine.py", f"key = '{old}'\n", "Start")
    rotated = repo.commit_file("engine.py", f"key = '{new}'\n", "Rotate")
    hidden = repo.commit_file(f"{name}.py", "import engine\n", "Hidden")
    found = check("Why does engine.py exist?")
    results = [found.verified(commit) for commit in (first, rotated, hidden)]
    assert not any(secret in repr(results) for secret in (old, new, name))
    assert [patch.complete for _, patch in results] == [False, True, True]
    assert results[1][0] is Move.SAME
    assert results[2][0] is Move.UP


def test_refining_keeps_the_earlier_order(repo: TestRepo, check: Check) -> None:
    commits = [repo.commit_file("engine.py", f"{number}\n", "Change") for number in range(8)]
    found = check("Why does engine.py exist?")

    def item(position: int, move: Move | None, required: bool = False) -> EvidenceItem:
        if move is None:
            return found.item(commits[position], required=required)
        return found.item(
            commits[position],
            required=required,
            verification=Verification.VERIFIED,
            patch=KeptPatch((), 0),
            move=move,
        )

    items = [
        item(0, Move.SAME, required=True),
        item(1, Move.UP, required=True),
        item(2, Move.DOWN),
        item(3, Move.SAME),
        item(4, Move.UP),
        item(5, Move.SAME),
        item(6, None, required=True),
        item(7, None),
    ]
    refined = refine(items, 20)
    assert [commits.index(entry.stored.commit.sha) for entry in refined] == [0, 1, 3, 4, 5, 2, 6, 7]
    assert refine(refined, 20) == refined


def test_refining_raises_commits_whose_patch_answers_better(repo: TestRepo, check: Check) -> None:
    commits = [repo.commit_file("engine.py", f"{number}\n", "Change") for number in range(4)]
    found = check("Why does engine.py exist?")
    items = [
        replace(
            found.item(commit),
            verification=Verification.VERIFIED,
            patch=KeptPatch((), 0),
            move=Move.SAME,
            strength=strength,
        )
        for commit, strength in zip(commits, (0.0, 0.0, 0.0, 0.9), strict=True)
    ]
    refined = [commits.index(entry.stored.commit.sha) for entry in refine(items, 1)]
    assert refined.index(3) < 3
    assert [number for number in refined if number != 3] == [0, 1, 2]


def test_strength_counts_asked_words_in_the_message_and_the_patch(
    repo: TestRepo, check: Check
) -> None:
    both = repo.commit_file("engine.py", "retry = 1\n", "Add retry")
    patch_only = repo.commit_file("engine.py", "retry = 2\n", "Change")
    neither = repo.commit_file("engine.py", "retry = 2\nother = 1\n", "More")
    found = check("Why does engine.py retry?")
    strengths = []
    for commit in (both, patch_only, neither):
        (read,) = found.source.read([commit])
        item = verify(found.item(commit), read, found.focus)
        assert isinstance(item, EvidenceItem)
        strengths.append(item.strength)
    assert strengths[0] > strengths[1] > strengths[2] == 0


def test_inconsistent_reads_are_refused(repo: TestRepo, check: Check) -> None:
    first = repo.commit_file("engine.py", "a\n", "Start")
    found = check("Why does engine.py exist?")
    with pytest.raises(ValueError, match="another commit"):
        verify(found.item(first), PatchRead("0" * 40, missing=True), found.focus)
    with pytest.raises(ValueError, match="a read gives"):
        PatchRead(first)
    with pytest.raises(ValueError, match="a read gives"):
        PatchRead(first, unreadable="damaged", missing=True)


def test_the_source_reports_the_index_policy(repo: TestRepo, store: Store, check: Check) -> None:
    repo.commit_file("engine.py", "a\n", "Start")
    found = check("Why does engine.py exist?")
    with store.open() as index:
        assert found.source.policy_version == index.policy_version


def test_stopping_early_closes_the_read(repo: TestRepo, check: Check) -> None:
    commits = [repo.commit_file("engine.py", f"{number}\n", "Change") for number in range(5)]
    found = check("Why does engine.py exist?")
    reading = found.source.read(commits)
    assert next(reading).commit == commits[0]
    reading.close()
    assert len(list(found.source.read(commits))) == 5
