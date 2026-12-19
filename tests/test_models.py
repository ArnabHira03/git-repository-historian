from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone

import pytest

from git_repository_historian.models import (
    COMPLETE,
    LINE_HISTORY_NOTE,
    BaselineReason,
    BlameMode,
    ChangeBase,
    ChangeKind,
    CloneState,
    Commit,
    CommitReference,
    CommitReferenceKind,
    Completeness,
    ContainsAnswer,
    EvidenceClass,
    FileChange,
    FileContent,
    HeadState,
    Identity,
    InspectResult,
    LimitKind,
    LimitRecord,
    LineCountGap,
    LineHistoryResult,
    LineHistoryStatus,
    MergeState,
    Message,
    ObjectFormat,
    PatchLineKind,
    Person,
    RefKind,
    RefPosition,
    RepoPath,
    Snapshot,
    WarningCode,
    decode_text,
)

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def person(offset_hours: int = 2) -> Person:
    tz = timezone(timedelta(hours=offset_hours))
    ident = Identity("Ann", "ann@example.com")
    return Person(ident, ident, datetime(2024, 1, 2, 3, 4, 5, tzinfo=tz))


def make_commit(parents: tuple[str, ...]) -> Commit:
    return Commit(
        sha=SHA_A,
        tree=SHA_C,
        parents=parents,
        author=person(),
        committer=person(-5),
        message=Message("subject\n"),
    )


def test_decode_text_valid_and_invalid() -> None:
    assert decode_text(b"abc") == ("abc", False)
    text, altered = decode_text(b"a\xffb")
    assert altered
    assert text == "a�b"


def test_repo_path_keeps_raw_bytes() -> None:
    p = RepoPath.from_bytes(b"dir/\xfe.txt")
    assert p.raw == b"dir/\xfe.txt"
    assert p.altered
    q = RepoPath.from_bytes(b"dir/a b\n.txt")
    assert not q.altered
    assert q.text == "dir/a b\n.txt"
    assert RepoPath.from_str("x/y") == RepoPath(b"x/y", "x/y", False)


def test_frozen_and_slotted() -> None:
    p = RepoPath.from_str("a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.text = "b"
    assert not hasattr(p, "__dict__")
    c = make_commit(())
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.sha = SHA_B


def test_person_requires_aware_datetime_and_keeps_offset() -> None:
    p = person(5)
    assert p.when.utcoffset() == timedelta(hours=5)
    ident = Identity("a", "b")
    with pytest.raises(ValueError):
        Person(ident, ident, datetime(2024, 1, 1))
    Person(ident, ident, datetime(2024, 1, 1, tzinfo=UTC))


def test_commit_merge_and_root_flags() -> None:
    root = make_commit(())
    assert root.is_root
    assert not root.is_merge
    merge = dataclasses.replace(
        make_commit((SHA_B, SHA_C)), changes_base=ChangeBase.FIRST_PARENT_OF_MERGE
    )
    assert merge.is_merge
    assert merge.parents == (SHA_B, SHA_C)
    assert merge.changes_base is ChangeBase.FIRST_PARENT_OF_MERGE
    boundary = dataclasses.replace(make_commit((SHA_B,)), missing_parents=(SHA_B,))
    assert boundary.at_boundary


def test_commit_is_hashable_and_comparable() -> None:
    assert make_commit((SHA_B,)) == make_commit((SHA_B,))
    assert hash(make_commit((SHA_B,))) == hash(make_commit((SHA_B,)))


def test_file_change_path_and_submodule() -> None:
    change = FileChange(
        ChangeKind.RENAMED,
        RepoPath.from_str("old"),
        RepoPath.from_str("new"),
        old_mode="100644",
        new_mode="100644",
        score=87,
        line_counts_missing=LineCountGap.TOO_LARGE,
    )
    assert change.path.text == "new"
    assert not change.is_submodule
    sub = FileChange(
        ChangeKind.SUBMODULE_POINTER,
        RepoPath.from_str("lib"),
        RepoPath.from_str("lib"),
        old_mode="160000",
        new_mode="160000",
    )
    assert sub.is_submodule
    deleted = FileChange(ChangeKind.DELETED, RepoPath.from_str("gone"), None)
    assert deleted.path.text == "gone"
    with pytest.raises(ValueError):
        _ = FileChange(ChangeKind.UNKNOWN, None, None).path


def test_message_truncation() -> None:
    assert not Message("x").truncated
    limit = LimitRecord(LimitKind.MESSAGE_SIZE, 1024, SHA_A)
    m = Message("x", truncation=limit, original_size=5000)
    assert m.truncated


def test_enum_values() -> None:
    assert [k.value for k in ChangeKind] == ["A", "D", "M", "R", "C", "T", "S", "X"]
    assert {k.value for k in RefKind} == {"head", "branch", "remote_branch", "tag"}
    assert {k.value for k in ContainsAnswer} == {"yes", "no", "unknown"}
    assert {k.value for k in MergeState} == {"merged", "unmerged", "unknown"}
    assert [k.value for k in EvidenceClass] == [
        "ancestor",
        "patch_match",
        "aggregate_patch_match",
        "no_match_found",
        "unknown",
    ]
    assert [k.value for k in LineHistoryStatus] == [
        "complete",
        "partial",
        "unknown",
        "unsupported",
        "invalid_range",
    ]
    assert {k.value for k in BlameMode} == {"strict", "semantic"}
    assert {k.value for k in BaselineReason} == {
        "caller",
        "remote_default",
        "main_or_master",
        "head_fallback",
    }
    assert PatchLineKind.NO_NEWLINE.value == "\\"
    assert WarningCode.OTHER.value == "other"
    assert CommitReferenceKind.REVERTS.value == "reverts"


def test_inspect_and_snapshot_construction() -> None:
    state = CloneState(bare=True, shallow=False, partial=False, single_branch=None, empty=True)
    result = InspectResult((2, 56, 1), ObjectFormat.SHA1, state, (), (), COMPLETE)
    assert result.state.single_branch is None
    head = HeadState(None, "refs/heads/main", detached=False)
    snap = Snapshot(
        ObjectFormat.SHA1,
        head,
        (RefPosition("refs/heads/main", RefKind.BRANCH, SHA_A),),
        (),
        None,
    )
    assert snap.certainty.completeness is Completeness.COMPLETE
    assert snap == dataclasses.replace(snap)
    assert isinstance(snap.refs, tuple)


def test_line_history_carries_note() -> None:
    r = LineHistoryResult(
        RepoPath.from_str("a.py"),
        SHA_A,
        1,
        3,
        LineHistoryStatus.COMPLETE,
        (),
        10,
        None,
        COMPLETE,
    )
    assert r.note == LINE_HISTORY_NOTE
    assert "not proof" in r.note


def test_reference_and_file_content() -> None:
    ref = CommitReference(CommitReferenceKind.CHERRY_PICKED_FROM, SHA_B, available=False)
    assert ref.available is False
    content = FileContent(RepoPath.from_str("a"), SHA_A, SHA_B, b"\x00\x01", 2)
    assert content.data == b"\x00\x01"
    assert content.size == 2
