from __future__ import annotations

import dataclasses
import inspect
from datetime import UTC, datetime

import pytest

from git_repository_historian.models import ChangeKind, Completeness
from git_repository_historian.redaction import models
from git_repository_historian.redaction.errors import (
    DirectConstructionError,
    ExternalLevelUnavailableError,
)
from git_repository_historian.redaction.models import (
    MARKER,
    SEAL,
    Category,
    ExternalCommit,
    ExternalFileChange,
    ExternalPerson,
    ExternalRecord,
    ExternalText,
    IdentifierType,
    LocalRecord,
    RedactedCertainty,
    RedactedText,
    RedactionGap,
    Removal,
    SafeName,
    WithholdReason,
    contains_marker,
)
from git_repository_historian.redaction.policy import EXTERNAL_POLICY, LOCAL_POLICY

REMOVAL = Removal(Category.TOKEN, "github", "message", 1)
RECORDS = [
    item
    for _, item in inspect.getmembers(models, inspect.isclass)
    if item.__module__ == models.__name__ and dataclasses.is_dataclass(item)
]
LOCAL_RECORDS = [item for item in RECORDS if issubclass(item, LocalRecord)]
EXTERNAL_RECORDS = [item for item in RECORDS if issubclass(item, ExternalRecord)]


def arguments(owner: type) -> dict[str, object]:
    return {f.name: None for f in dataclasses.fields(owner)}


@pytest.mark.parametrize("owner", RECORDS)
def test_records_are_frozen_and_slotted(owner: type) -> None:
    assert owner.__dataclass_params__.frozen
    assert "__slots__" in vars(owner)


@pytest.mark.parametrize("owner", LOCAL_RECORDS)
def test_local_records_refuse_direct_construction(owner: type) -> None:
    with pytest.raises(TypeError):
        owner(**arguments(owner))
    with pytest.raises(DirectConstructionError):
        owner(seal=object(), **arguments(owner))


def test_replace_cannot_change_a_redacted_value() -> None:
    text = RedactedText(seal=SEAL, text=MARKER, removals=(REMOVAL,))
    with pytest.raises((TypeError, ValueError)):
        dataclasses.replace(text, text="raw")
    with pytest.raises(DirectConstructionError):
        dataclasses.replace(text, seal=None, text="raw")
    with pytest.raises(dataclasses.FrozenInstanceError):
        text.text = "raw"


@pytest.mark.parametrize("owner", EXTERNAL_RECORDS)
def test_external_records_cannot_be_created(owner: type) -> None:
    with pytest.raises(ExternalLevelUnavailableError):
        owner(**arguments(owner))


def test_external_types_omit_fingerprints_and_content_ids() -> None:
    names = {f.name for owner in EXTERNAL_RECORDS for f in dataclasses.fields(owner)}
    assert not names & {"fingerprint", "tree", "old_object", "new_object", "mailmap_blob"}
    assert {ExternalCommit, ExternalFileChange, ExternalPerson, ExternalText} <= set(
        EXTERNAL_RECORDS
    )


def test_seal_is_not_a_field_and_not_shown() -> None:
    text = RedactedText(seal=SEAL, text="fine")
    assert "seal" not in {f.name for f in dataclasses.fields(text)}
    assert "seal" not in repr(text)


def test_withheld_text_must_be_the_marker() -> None:
    with pytest.raises(ValueError, match="marker"):
        RedactedText(seal=SEAL, text="raw", withheld=WithholdReason.RULE_FAILED)
    text = RedactedText(seal=SEAL, text=MARKER, withheld=WithholdReason.RULE_FAILED)
    assert text.withheld is WithholdReason.RULE_FAILED


def test_hidden_name_must_be_the_marker() -> None:
    with pytest.raises(ValueError, match="marker"):
        SafeName(seal=SEAL, identifier=IdentifierType.PATH, text="raw", fingerprint="ab")
    name = SafeName(seal=SEAL, identifier=IdentifierType.PATH, text=MARKER, fingerprint="ab")
    assert name.hidden


def test_name_with_removals_needs_a_fingerprint() -> None:
    with pytest.raises(ValueError, match="fingerprint"):
        SafeName(seal=SEAL, identifier=IdentifierType.BRANCH, text=MARKER, removals=(REMOVAL,))
    with pytest.raises(ValueError, match="fingerprint"):
        SafeName(
            seal=SEAL,
            identifier=IdentifierType.BRANCH,
            text=MARKER,
            withheld=WithholdReason.TIME_LIMIT,
        )


def test_altered_name_stays_visible_with_a_fingerprint() -> None:
    with pytest.raises(ValueError, match="fingerprint"):
        SafeName(seal=SEAL, identifier=IdentifierType.PATH, text="caf\ufffd", altered=True)
    name = SafeName(
        seal=SEAL, identifier=IdentifierType.PATH, text="caf\ufffd", fingerprint="a", altered=True
    )
    assert not name.hidden


def test_visible_name_may_contain_the_marker_text() -> None:
    name = SafeName(seal=SEAL, identifier=IdentifierType.PATH, text=f"docs/{MARKER}.md")
    assert not name.hidden
    assert contains_marker(name.text)


def test_redaction_gaps_prevent_complete() -> None:
    gap = RedactionGap(WithholdReason.SIZE_LIMIT, "message", 1)
    with pytest.raises(ValueError, match="complete"):
        RedactedCertainty(seal=SEAL, completeness=Completeness.COMPLETE, redaction_gaps=(gap,))
    certainty = RedactedCertainty(
        seal=SEAL, completeness=Completeness.PARTIAL, redaction_gaps=(gap,)
    )
    assert certainty.redaction_gaps == (gap,)


def test_only_failures_count_as_gaps() -> None:
    failures = {reason for reason in WithholdReason if reason.is_failure}
    assert failures == {
        WithholdReason.RULE_FAILED,
        WithholdReason.SIZE_LIMIT,
        WithholdReason.TIME_LIMIT,
        WithholdReason.SECRET_REMAINED,
    }
    with pytest.raises(ValueError, match="failure"):
        RedactionGap(WithholdReason.KEY_FILE, "content", 1)


def test_counts_must_be_positive() -> None:
    with pytest.raises(ValueError, match="count"):
        Removal(Category.TOKEN, "github", "message", 0)
    with pytest.raises(ValueError, match="count"):
        RedactionGap(WithholdReason.RULE_FAILED, "message", 0)


def test_removal_records_only_agreed_details() -> None:
    assert [f.name for f in dataclasses.fields(Removal)] == [
        "category",
        "detector",
        "field",
        "count",
    ]


def test_policies() -> None:
    assert LOCAL_POLICY.available
    assert not EXTERNAL_POLICY.available
    assert LOCAL_POLICY.categories < EXTERNAL_POLICY.categories
    assert EXTERNAL_POLICY.categories - LOCAL_POLICY.categories == {
        Category.EMAIL,
        Category.PHONE_NUMBER,
        Category.CARD_NUMBER,
        Category.INTERNAL_HOST,
        Category.IP_ADDRESS,
    }


def test_external_construction_fails_with_real_values() -> None:
    with pytest.raises(ExternalLevelUnavailableError):
        ExternalPerson(alias="person-1", when=datetime.now(UTC))
    with pytest.raises(ExternalLevelUnavailableError):
        ExternalFileChange(kind=ChangeKind.ADDED, old_path=None, new_path=None)
