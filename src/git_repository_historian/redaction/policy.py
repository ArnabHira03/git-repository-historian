from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from functools import cache
from importlib import metadata, resources
from types import MappingProxyType
from typing import Final

from git_repository_historian.models import (
    Certainty,
    ChosenCommit,
    Commit,
    CommitReference,
    CommitText,
    FileChange,
    FilePatch,
    Gap,
    HeadChange,
    HeadState,
    Hunk,
    Identity,
    LimitRecord,
    Message,
    PatchEntry,
    PatchLine,
    PatchResult,
    Person,
    ReaderWarning,
    Ref,
    RefChange,
    RefChanges,
    RefPosition,
    RefsResult,
    RepoPath,
    Snapshot,
    StreamSummary,
)
from git_repository_historian.reader.limits import KIB, MIB
from git_repository_historian.redaction.models import Category


class Level(StrEnum):
    LOCAL = "local"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True)
class Policy:
    level: Level
    categories: frozenset[Category]
    available: bool


_SECRETS: Final = frozenset(
    {
        Category.PRIVATE_KEY,
        Category.TOKEN,
        Category.PASSWORD,
        Category.ENVIRONMENT_VALUE,
        Category.USER_PATTERN,
        Category.UNFINISHED_TEXT,
    }
)

LOCAL_POLICY: Final = Policy(Level.LOCAL, _SECRETS, available=True)
EXTERNAL_POLICY: Final = Policy(Level.EXTERNAL, frozenset(Category), available=False)


@dataclass(frozen=True, slots=True)
class RedactionLimits:
    field_characters: int = MIB
    piece_characters: int = 16 * KIB
    overlap_characters: int = 2 * KIB
    field_seconds: float = 10.0
    patch_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not 0 < 4 * self.overlap_characters <= self.piece_characters:
            raise ValueError("pieces must be at least four times the overlap")


@cache
def _rules_digest() -> str:
    digest = hashlib.sha256()
    files = [entry for entry in resources.files(__package__).iterdir() if entry.name[-3:] == ".py"]
    if not files:
        raise RuntimeError("the policy version needs the source files of the redaction rules")
    for entry in sorted(files, key=lambda item: item.name):
        for part in (entry.name.encode(), entry.read_bytes()):
            digest.update(len(part).to_bytes(8, "big") + part)
    return digest.hexdigest()


def policy_version(policy: Policy, limits: RedactionLimits, settings: str | None) -> str:
    content = {
        "level": policy.level,
        "categories": sorted(policy.categories),
        "library": metadata.version("detect-secrets"),
        "rules": _rules_digest(),
        "limits": asdict(limits),
        "settings": settings,
    }
    digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return f"{policy.level}-{digest[:32]}"


class FieldDecision(StrEnum):
    SCAN = "scan"
    COPY = "copy"
    FINGERPRINT = "fingerprint"
    DROP = "drop"
    CONVERT = "convert"


_SCAN: Final = FieldDecision.SCAN
_COPY: Final = FieldDecision.COPY
_FINGERPRINT: Final = FieldDecision.FINGERPRINT
_DROP: Final = FieldDecision.DROP
_CONVERT: Final = FieldDecision.CONVERT

FIELD_DECISIONS: Final[Mapping[type, Mapping[str, FieldDecision]]] = MappingProxyType(
    {
        LimitRecord: {"kind": _COPY, "value": _COPY, "affected": _SCAN},
        Gap: {"cause": _COPY, "affected": _SCAN, "object_ids": _COPY, "limit": _CONVERT},
        Certainty: {"completeness": _COPY, "reasons": _CONVERT},
        ReaderWarning: {"code": _COPY, "message": _SCAN, "object_id": _COPY},
        RepoPath: {"raw": _DROP, "text": _FINGERPRINT, "altered": _COPY},
        Message: {
            "text": _SCAN,
            "altered": _COPY,
            "truncation": _CONVERT,
            "original_size": _COPY,
        },
        RefPosition: {
            "name": _FINGERPRINT,
            "kind": _COPY,
            "target": _COPY,
            "symbolic_target": _FINGERPRINT,
            "name_raw": _DROP,
            "symbolic_target_raw": _DROP,
        },
        HeadState: {
            "sha": _COPY,
            "symbolic_target": _FINGERPRINT,
            "detached": _COPY,
            "symbolic_target_raw": _DROP,
        },
        Snapshot: {
            "object_format": _COPY,
            "head": _CONVERT,
            "refs": _CONVERT,
            "shallow_boundary": _COPY,
            "mailmap_blob": _COPY,
            "certainty": _CONVERT,
            "warnings": _CONVERT,
        },
        Ref: {
            "name": _FINGERPRINT,
            "kind": _COPY,
            "target": _COPY,
            "target_type": _COPY,
            "peeled_commit": _COPY,
            "tag_message": _CONVERT,
            "symbolic_target": _FINGERPRINT,
            "name_raw": _DROP,
            "symbolic_target_raw": _DROP,
        },
        RefsResult: {
            "head": _CONVERT,
            "refs": _CONVERT,
            "certainty": _CONVERT,
            "warnings": _CONVERT,
        },
        Identity: {"name": _SCAN, "email": _SCAN, "altered": _COPY},
        Person: {"raw": _CONVERT, "mapped": _CONVERT, "when": _COPY},
        FileChange: {
            "kind": _COPY,
            "old_path": _CONVERT,
            "new_path": _CONVERT,
            "old_mode": _COPY,
            "new_mode": _COPY,
            "old_object": _COPY,
            "new_object": _COPY,
            "score": _COPY,
            "added_lines": _COPY,
            "deleted_lines": _COPY,
            "line_counts_missing": _COPY,
        },
        CommitReference: {"kind": _COPY, "object_id": _COPY, "available": _COPY},
        Commit: {
            "sha": _COPY,
            "tree": _COPY,
            "parents": _COPY,
            "author": _CONVERT,
            "committer": _CONVERT,
            "message": _CONVERT,
            "changes": _CONVERT,
            "changes_base": _COPY,
            "changes_unknown": _COPY,
            "changes_total": _COPY,
            "changes_truncation": _CONVERT,
            "rename_detection": _COPY,
            "missing_parents": _COPY,
            "references": _CONVERT,
            "gaps": _CONVERT,
            "warnings": _CONVERT,
        },
        StreamSummary: {
            "delivered": _COPY,
            "last_delivered": _COPY,
            "certainty": _CONVERT,
            "warnings": _CONVERT,
        },
        RefChange: {
            "name": _FINGERPRINT,
            "kind": _COPY,
            "change": _COPY,
            "old_target": _COPY,
            "new_target": _COPY,
            "name_raw": _DROP,
        },
        HeadChange: {"old": _CONVERT, "new": _CONVERT},
        RefChanges: {
            "changes": _CONVERT,
            "head_change": _CONVERT,
            "newly_reachable": _COPY,
            "newly_unreachable": _COPY,
            "full_read_required": _COPY,
            "mailmap_changed": _COPY,
            "certainty": _CONVERT,
            "warnings": _CONVERT,
        },
        PatchLine: {
            "kind": _COPY,
            "content": _SCAN,
            "old_number": _COPY,
            "new_number": _COPY,
        },
        Hunk: {
            "old_start": _COPY,
            "old_count": _COPY,
            "new_start": _COPY,
            "new_count": _COPY,
            "section": _SCAN,
            "lines": _CONVERT,
        },
        FilePatch: {
            "change": _CONVERT,
            "binary": _COPY,
            "hunks": _CONVERT,
            "raw": _DROP,
            "truncation": _CONVERT,
            "content_missing": _COPY,
            "too_large": _COPY,
        },
        PatchResult: {
            "commit": _COPY,
            "parent": _COPY,
            "parent_number": _COPY,
            "files": _CONVERT,
            "certainty": _CONVERT,
            "truncation": _CONVERT,
            "warnings": _CONVERT,
        },
        PatchEntry: {"commit": _COPY, "result": _CONVERT, "skipped": _COPY},
        CommitText: {"author": _CONVERT, "message": _CONVERT},
        ChosenCommit: {
            "sha": _COPY,
            "reading": _COPY,
            "text": _CONVERT,
            "reachability": _COPY,
            "gap": _CONVERT,
        },
    }
)
