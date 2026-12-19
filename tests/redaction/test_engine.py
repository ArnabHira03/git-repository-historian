from __future__ import annotations

from collections.abc import Iterator

import pytest

from git_repository_historian.models import (
    ChangeKind,
    FileChange,
    FilePatch,
    Hunk,
    LimitKind,
    LimitRecord,
    PatchLine,
    PatchLineKind,
    RepoPath,
)
from git_repository_historian.redaction.detectors import Span
from git_repository_historian.redaction.engine import (
    PIECE_RULES,
    CleanHunk,
    Redactor,
    merge_spans,
)
from git_repository_historian.redaction.models import MARKER, Category, WithholdReason
from git_repository_historian.redaction.policy import RedactionLimits
from tests.redaction.keys import body, pem
from tests.redaction.secrets import ALNUM, Planted, planted_secrets

PLANTED = planted_secrets(19)
FRAGMENT = 6
TOKEN = "ghp_" + ALNUM[:36]


def fragments(secret: str) -> set[str]:
    return {secret[i : i + FRAGMENT] for i in range(len(secret) - FRAGMENT + 1)}


def leaked(secret: str, text: str) -> bool:
    return any(part in text for part in fragments(secret))


def hunk(*lines: str | bytes, section: bytes = b"", start: int = 1) -> Hunk:
    old = new = start
    built: list[PatchLine] = []
    for item in lines:
        raw = item.encode() if isinstance(item, str) else item
        kind = PatchLineKind(raw[:1].decode())
        in_old = kind in (PatchLineKind.CONTEXT, PatchLineKind.DELETED)
        in_new = kind in (PatchLineKind.CONTEXT, PatchLineKind.ADDED)
        built.append(PatchLine(kind, raw[1:], old if in_old else None, new if in_new else None))
        old += in_old
        new += in_new
    return Hunk(start, old - start, start, new - start, section, tuple(built))


def patch(
    *hunks: Hunk, old: str | None = "a.txt", new: str | None = "a.txt", cut: bool = False
) -> FilePatch:
    change = FileChange(
        ChangeKind.MODIFIED,
        RepoPath.from_str(old) if old else None,
        RepoPath.from_str(new) if new else None,
    )
    limit = LimitRecord(LimitKind.PATCH_FILE_SIZE, 1, "file patch") if cut else None
    return FilePatch(change, False, hunks, b"", truncation=limit)


def texts(result: CleanHunk) -> list[str]:
    return [line.text for line in result.lines]


class StubRule:
    name = "stub"
    category = Category.TOKEN
    needs = ()
    same_line = False

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def find(self, text: str) -> Iterator[Span]:
        if "trigger" in text:
            if self.error is not None:
                raise self.error
            yield Span(0, 1, self.category, self.name)


class Clock:
    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


@pytest.mark.parametrize("item", PLANTED, ids=lambda item: f"{item.detector}-{item.label}")
def test_planted_secret_is_removed_from_text_and_both_patch_sides(item: Planted) -> None:
    redactor = Redactor()
    cleaned = redactor.redact_text(f"intro\n{item.text}\noutro", "message")
    assert cleaned.withheld is None
    assert cleaned.removals
    assert not leaked(item.secret, repr(cleaned))
    for mark in " -+":
        result = redactor.redact_file(patch(hunk(" intro", mark + item.text, " outro")))
        assert result[0].withheld is None
        assert not leaked(item.secret, repr(result))
        assert texts(result[0])[::2] == ["intro", "outro"]


def test_harmless_text_is_returned_unchanged() -> None:
    cleaned = Redactor().redact_text("Fix the parser\n\nCo-authored-by: A <a@b.c>\n", "message")
    assert cleaned.text == "Fix the parser\n\nCo-authored-by: A <a@b.c>\n"
    assert (cleaned.removals, cleaned.altered, cleaned.withheld) == ((), False, None)


def test_removal_details_count_overlapping_matches_once() -> None:
    cleaned = Redactor().redact_text(f'password = "{TOKEN}" and {TOKEN}', "message")
    assert cleaned.text == f'password = "{MARKER}" and {MARKER}'
    assert sum(removal.count for removal in cleaned.removals) == 2
    assert {removal.field for removal in cleaned.removals} == {"message"}


def test_merge_keeps_the_label_of_the_longest_match() -> None:
    spans = [
        Span(0, 4, Category.TOKEN, "short"),
        Span(2, 12, Category.PASSWORD, "long"),
        Span(12, 14, Category.TOKEN, "next"),
        Span(20, 20, Category.TOKEN, "empty"),
    ]
    assert merge_spans(spans) == [
        Span(0, 12, Category.PASSWORD, "long"),
        Span(12, 14, Category.TOKEN, "next"),
    ]


def test_invalid_utf8_is_marked_and_still_scanned() -> None:
    cleaned = Redactor().redact_text(b"\xff " + TOKEN.encode(), "message")
    assert cleaned.altered
    assert cleaned.text == f"\ufffd {MARKER}"


@pytest.mark.parametrize("offset", [0, 1, 2047, 14_300, 14_336, 16_350, 16_384, 30_000])
@pytest.mark.parametrize("filler", [" ", "ab, "])
def test_secret_in_a_long_line_is_removed_at_any_offset(offset: int, filler: str) -> None:
    before = (filler * offset)[:offset]
    text = f"{before} {TOKEN} {filler * 10_000}"
    cleaned = Redactor().redact_text(text, "message")
    assert cleaned.withheld is None
    assert cleaned.text == f"{before} {MARKER} {filler * 10_000}"


def test_token_longer_than_the_overlap_is_fully_removed() -> None:
    item = next(found for found in PLANTED if found.label == "signed")
    token = item.secret + ALNUM * 100
    for offset in range(8_000, 17_000, 900):
        cleaned = Redactor().redact_text(f"{'a, ' * (offset // 3)}{token} end", "message")
        assert not leaked(ALNUM, cleaned.text), offset


def test_cut_text_loses_its_unfinished_word() -> None:
    cleaned = Redactor().redact_text("see ghp_abcdef", "message", truncated=True)
    assert cleaned.text == f"see {MARKER}"
    assert cleaned.removals[0].category is Category.UNFINISHED_TEXT


def test_section_cut_by_git_loses_its_unfinished_word() -> None:
    section = ("x = 1 # " + "y " * 30 + TOKEN).encode()[:80]
    assert len(section) == 80
    result = Redactor().redact_file(patch(hunk("+a", section=section)))
    assert result[0].section.text.endswith(f" {MARKER}")


def test_size_limit_withholds_only_that_field() -> None:
    redactor = Redactor(RedactionLimits(field_characters=100))
    assert redactor.redact_text("a" * 101, "message").withheld is WithholdReason.SIZE_LIMIT
    assert redactor.redact_text("a" * 100, "message").withheld is None
    small, large = hunk("+fine"), hunk(*["+" + "a" * 30] * 5)
    first, second = redactor.redact_file(patch(small, large))
    assert (first.withheld, second.withheld) == (None, WithholdReason.SIZE_LIMIT)
    assert texts(second) == [MARKER] * 5


def test_time_limit_withholds() -> None:
    redactor = Redactor(clock=Clock(6.0))
    assert redactor.redact_text("text", "message").withheld is WithholdReason.TIME_LIMIT
    result = redactor.redact_file(patch(hunk("+text")))
    assert result[0].withheld is WithholdReason.TIME_LIMIT


def test_passed_deadline_applies_to_later_hunks() -> None:
    redactor = Redactor()
    result = redactor.redact_file(patch(hunk("+text")), deadline=0.0)
    assert result[0].withheld is WithholdReason.TIME_LIMIT


def test_crashing_rule_withholds_only_its_field() -> None:
    rules = (*PIECE_RULES, StubRule(RuntimeError(TOKEN)))
    redactor = Redactor(piece_rules=rules)
    cleaned = redactor.redact_text(f"trigger {TOKEN}", "message")
    assert cleaned.withheld is WithholdReason.RULE_FAILED
    assert cleaned.text == MARKER
    assert not leaked(TOKEN, repr(cleaned))
    assert redactor.redact_text("fine", "message").withheld is None
    first, second = redactor.redact_file(patch(hunk("+trigger"), hunk("+fine")))
    assert first.withheld is WithholdReason.RULE_FAILED
    assert texts(second) == ["fine"]


def test_failed_second_scan_withholds() -> None:
    redactor = Redactor(piece_rules=(StubRule(),))
    cleaned = redactor.redact_text("a trigger", "message")
    assert cleaned.withheld is WithholdReason.SECRET_REMAINED
    result = redactor.redact_file(patch(hunk("+a trigger")))
    assert result[0].withheld is WithholdReason.SECRET_REMAINED


def test_patch_keeps_line_count_and_marks_each_line_of_a_key() -> None:
    key = pem("RSA PRIVATE KEY").split("\n")
    result = Redactor().redact_file(patch(hunk(" before", *("+" + k for k in key), " after")))
    assert texts(result[0]) == ["before", *[MARKER] * len(key), "after"]


def test_key_on_one_side_leaves_the_other_side_alone() -> None:
    key = pem("RSA PRIVATE KEY").split("\n")
    lines = [line for pair in zip(key, range(len(key)), strict=True) for line in pair]
    mixed = [f"-{item}" if isinstance(item, str) else f"+plain {item}" for item in lines]
    result = Redactor().redact_file(patch(hunk(*mixed)))
    assert texts(result[0])[::2] == [MARKER] * len(key)
    assert texts(result[0])[1::2] == [f"plain {number}" for number in range(len(key))]


def test_context_line_gets_removals_from_either_side() -> None:
    key = pem("RSA PRIVATE KEY").split("\n")
    lines = ["-" + key[0], "+harmless", *(" " + k for k in key[1:-1]), "-" + key[-1], "+other"]
    result = Redactor().redact_file(patch(hunk(*lines)))
    assert texts(result[0]) == [MARKER, "harmless", *[MARKER] * (len(key) - 2), MARKER, "other"]


def test_key_split_across_hunks_is_removed_everywhere() -> None:
    key = pem("RSA PRIVATE KEY").split("\n")
    first = hunk(" " + key[0], "-" + key[1], "+" + key[1][::-1])
    middle = hunk(*(" " + k for k in key[4:7]), section=key[3].encode(), start=5)
    result = Redactor().redact_file(patch(first, middle))
    assert texts(result[0]) == [MARKER] * 3
    assert texts(result[1]) == [MARKER] * 3
    assert result[1].section.text == MARKER


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("id_rsa", "id_rsa", WithholdReason.KEY_FILE),
        ("id_rsa", "notes.txt", WithholdReason.KEY_FILE),
        (None, "store.kdbx", WithholdReason.CREDENTIAL_CONTAINER),
        ("home/.netrc", None, WithholdReason.CREDENTIAL_CONTAINER),
    ],
)
def test_sensitive_file_is_withheld(old: str | None, new: str | None, reason: object) -> None:
    result = Redactor().redact_file(patch(hunk("+a", "+b", section=b"c"), old=old, new=new))
    assert texts(result[0]) == [MARKER, MARKER]
    assert result[0].section.text == MARKER
    assert result[0].withheld is reason


def test_possible_key_file_depends_on_its_content() -> None:
    redactor = Redactor()
    reason = WithholdReason.POSSIBLE_KEY_FILE
    added = [hunk("+title = Welcome"), hunk("+" + body(size=48)), hunk(b"+\xff\xfe")]
    results = [redactor.redact_file(patch(item, new="x.key"))[0].withheld for item in added]
    assert results == [None, reason, reason]
    certificate = hunk(*("+" + line for line in pem("CERTIFICATE").split("\n")))
    assert redactor.redact_file(patch(certificate, new="x.pem"))[0].withheld is None


def test_environment_file_keeps_names_only() -> None:
    result = Redactor().redact_file(
        patch(hunk("-PORT=80", "+PORT=81", " NAME='x y'", section=b"HOST=h"), new=".env")
    )
    assert texts(result[0]) == [f"PORT={MARKER}", f"PORT={MARKER}", f"NAME='{MARKER}'"]
    assert result[0].section.text == f"HOST={MARKER}"


def test_renamed_environment_file_is_still_protected() -> None:
    result = Redactor().redact_file(patch(hunk("+PORT=81"), old=".env", new="notes.txt"))
    assert texts(result[0]) == [f"PORT={MARKER}"]


def test_sensitive_environment_name_is_removed() -> None:
    result = Redactor().redact_file(patch(hunk(f"+{TOKEN}=1"), new=".env"))
    assert not leaked(TOKEN, repr(result))


def test_unreadable_environment_hunk_is_withheld_alone() -> None:
    bad, good = hunk('+end of value"', "+B=2"), hunk("+C=3", start=9)
    first, second = Redactor().redact_file(patch(bad, good, new=".env"))
    assert first.withheld is WithholdReason.UNREADABLE_ENVIRONMENT_FILE
    assert texts(second) == [f"C={MARKER}"]


def test_cut_patch_loses_its_last_unfinished_word() -> None:
    redactor = Redactor()
    lines = hunk(" whole line", "+see ghp_abcdef")
    assert texts(redactor.redact_file(patch(lines, cut=True))[0]) == [
        "whole line",
        f"see {MARKER}",
    ]
    assert texts(redactor.redact_file(patch(lines))[0])[1] == "see ghp_abcdef"


def test_no_newline_mark_is_kept() -> None:
    result = Redactor().redact_file(patch(hunk("+a", "\\ No newline at end of file")))
    assert texts(result[0]) == ["a", " No newline at end of file"]


def test_limits_must_leave_room_for_the_overlap() -> None:
    with pytest.raises(ValueError, match="overlap"):
        RedactionLimits(piece_characters=100, overlap_characters=50)
