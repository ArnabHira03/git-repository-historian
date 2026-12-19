from __future__ import annotations

from collections.abc import Iterator

from git_repository_historian.models import (
    COMPLETE,
    HeadState,
    ObjectFormat,
    ReaderWarning,
    RefKind,
    RefPosition,
    RepoPath,
    Snapshot,
    WarningCode,
)
from git_repository_historian.redaction.convert import BoundedCache, Cleaner, Converter
from git_repository_historian.redaction.detectors import Span
from git_repository_historian.redaction.engine import Redactor
from git_repository_historian.redaction.fingerprints import Fingerprinter
from git_repository_historian.redaction.models import (
    MARKER,
    Category,
    IdentifierType,
    WithholdReason,
)

HIDDEN = "refs/heads/secret-project"


class WholeNameRule:
    name = "whole_name"
    category = Category.TOKEN
    needs = ()
    same_line = False

    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None

    def find(self, text: str) -> Iterator[Span]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if text in (HIDDEN, f"{HIDDEN}-two"):
            yield Span(0, len(text), self.category, self.name)


def cleaner(rule: WholeNameRule) -> Cleaner:
    redactor = Redactor(whole_text_rules=(), piece_rules=(rule,))
    return Cleaner(redactor, Fingerprinter(bytes(32)), "test")


def test_hidden_names_are_replaced_in_labels_that_no_rule_would_catch() -> None:
    names = [HIDDEN, f"{HIDDEN}-two", "refs/heads/main"]
    warnings = [ReaderWarning(WarningCode.OTHER, f"{name} is odd") for name in names]
    snapshot = Snapshot(
        ObjectFormat.SHA1,
        HeadState(None, "refs/heads/main", False),
        tuple(RefPosition(name, RefKind.BRANCH, "a" * 40) for name in names),
        (),
        None,
        COMPLETE,
        tuple(warnings),
    )
    result = Converter(cleaner(WholeNameRule())).snapshot(snapshot)
    assert [w.message.text for w in result.warnings] == [
        f"{MARKER} is odd",
        f"{MARKER} is odd",
        "refs/heads/main is odd",
    ]
    removal = result.warnings[0].message.removals[0]
    assert (removal.detector, removal.field, removal.count) == ("whole_name", "warning", 1)
    assert result.warnings[2].message.removals == ()


def test_results_are_reused_but_failures_are_not() -> None:
    rule = WholeNameRule()
    clean = cleaner(rule)
    path = RepoPath.from_str("a.txt")

    def name() -> WithholdReason | None:
        found = clean.name(IdentifierType.PATH, path.text, path.raw, path.altered)
        return found.withheld

    rule.error = ValueError("raw")
    assert name() is WithholdReason.RULE_FAILED
    assert clean.short("text", "email").withheld is WithholdReason.RULE_FAILED
    rule.error = None
    assert name() is None
    assert clean.short("text", "email").withheld is None
    calls = rule.calls
    assert name() is None
    assert clean.short("text", "email").text == "text"
    assert rule.calls == calls


def test_same_text_as_path_and_branch_has_different_fingerprints() -> None:
    clean = cleaner(WholeNameRule())
    path, branch = (
        clean.name(kind, HIDDEN, HIDDEN.encode(), False)
        for kind in (IdentifierType.PATH, IdentifierType.BRANCH)
    )
    assert path.hidden and branch.hidden
    assert path.fingerprint != branch.fingerprint


def test_cache_keeps_a_fixed_number_of_recent_items() -> None:
    cache: BoundedCache[int] = BoundedCache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1
    cache.put("c", 3)
    assert len(cache) == 2
    assert cache.get("b") is None
    assert cache.get("a") == 1
