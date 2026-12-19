from __future__ import annotations

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    Completeness,
    ContainsAnswer,
    GapCause,
    LimitKind,
    LimitRecord,
    MergeState,
)
from git_repository_historian.reader.coverage import (
    answer_or_unknown,
    branches_not_fetched_gap,
    combine,
    contains_answer,
    damaged_object_gap,
    is_complete,
    limit_gap,
    merge_gaps,
    merge_state,
    missing_object_gap,
    partial,
    shallow_gap,
    unknown,
    with_gaps,
)

SHA = "d" * 40


def test_gap_builders() -> None:
    assert shallow_gap("history", SHA).cause is GapCause.SHALLOW_BOUNDARY
    assert shallow_gap("history", SHA).object_ids == (SHA,)
    assert missing_object_gap("blob").cause is GapCause.MISSING_OBJECT
    assert missing_object_gap("blob").object_ids == ()
    assert damaged_object_gap("x", SHA).cause is GapCause.DAMAGED_OBJECT
    assert branches_not_fetched_gap("refs").cause is GapCause.BRANCHES_NOT_FETCHED
    limit = LimitRecord(LimitKind.PATCH_FILE_SIZE, 1024, "a.txt")
    g = limit_gap(limit)
    assert g.cause is GapCause.LIMIT_REACHED
    assert g.affected == "a.txt"
    assert g.limit is limit
    assert limit_gap(limit, "other").affected == "other"


def test_combine_empty_and_all_complete() -> None:
    assert combine() == COMPLETE
    assert combine(COMPLETE, COMPLETE) == COMPLETE


def test_combine_worst_wins() -> None:
    g1 = shallow_gap("a")
    g2 = missing_object_gap("b")
    assert combine(COMPLETE, partial(g1)).completeness is Completeness.PARTIAL
    assert combine(partial(g1), unknown(g2), COMPLETE).completeness is Completeness.UNKNOWN
    assert combine(unknown(g2), partial(g1)).completeness is Completeness.UNKNOWN


def test_combine_merges_reasons_in_order_without_duplicates() -> None:
    g1 = shallow_gap("a", SHA)
    g2 = missing_object_gap("b")
    g3 = damaged_object_gap("c")
    result = combine(partial(g1, g2), unknown(g2, g3), partial(g1))
    assert result.reasons == (g1, g2, g3)


def test_partial_and_unknown_deduplicate() -> None:
    g = shallow_gap("a")
    assert partial(g, g) == Certainty(Completeness.PARTIAL, (g,))
    assert unknown(g, g).reasons == (g,)


def test_merge_gaps() -> None:
    g1, g2 = shallow_gap("a"), shallow_gap("b")
    assert merge_gaps([g1, g2], [g2, g1]) == (g1, g2)


def test_with_gaps() -> None:
    g = shallow_gap("a")
    assert with_gaps(COMPLETE) == COMPLETE
    assert with_gaps(COMPLETE, g) == partial(g)
    u = unknown(missing_object_gap("x"))
    assert with_gaps(u, g).completeness is Completeness.UNKNOWN
    assert with_gaps(u, g).reasons[-1] == g


def test_is_complete() -> None:
    assert is_complete(COMPLETE)
    assert not is_complete(partial(shallow_gap("a")))


def test_answer_or_unknown_only_negative_when_complete() -> None:
    assert answer_or_unknown((), COMPLETE) == ()
    assert answer_or_unknown((), partial(shallow_gap("a"))) is None
    assert answer_or_unknown(False, unknown()) is None


def test_contains_answer() -> None:
    p = partial(shallow_gap("a"))
    assert contains_answer(True, COMPLETE) is ContainsAnswer.YES
    assert contains_answer(True, p) is ContainsAnswer.YES
    assert contains_answer(False, COMPLETE) is ContainsAnswer.NO
    assert contains_answer(False, p) is ContainsAnswer.UNKNOWN
    assert contains_answer(None, COMPLETE) is ContainsAnswer.UNKNOWN


def test_merge_state() -> None:
    p = partial(shallow_gap("a"))
    assert merge_state(True, p) is MergeState.MERGED
    assert merge_state(False, COMPLETE) is MergeState.UNMERGED
    assert merge_state(False, p) is MergeState.UNKNOWN
    assert merge_state(None, COMPLETE) is MergeState.UNKNOWN
