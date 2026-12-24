from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Protocol

from git_repository_historian.redaction.models import RedactedChosenCommit
from git_repository_historian.redaction.wrapper import RedactingReader
from git_repository_historian.store.sync import IndexOptions


class CommitSource(Protocol):
    @property
    def policy_version(self) -> str: ...

    def read(
        self, commits: Sequence[str], seconds: float, /
    ) -> tuple[RedactedChosenCommit, ...]: ...


class GitCommits:
    __slots__ = ("_reader",)

    def __init__(self, reader: RedactingReader) -> None:
        self._reader = reader

    @property
    def policy_version(self) -> str:
        return self._reader.policy_version

    def read(self, commits: Sequence[str], seconds: float, /) -> tuple[RedactedChosenCommit, ...]:
        return self._reader.chosen_commits(self._reader.snapshot(), commits, seconds=seconds)


def open_commits(
    path: str | os.PathLike[str], repository_id: str, options: IndexOptions
) -> CommitSource:
    return GitCommits(
        RedactingReader(
            path,
            repository_id=repository_id,
            key_folder=options.key_folder,
            settings_folder=options.settings_folder,
            allow_paths=options.allow_paths,
            limits=options.limits,
            redaction_limits=options.redaction_limits,
            git_path=options.git_path,
        )
    )
