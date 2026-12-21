from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final

from git_repository_historian.analysers.models import Analyser, Exclusion
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.aggregates import EVERYTHING, ReadView
from git_repository_historian.store.models import Counted, LeftOut, Selection

KEEPS_BULK: Final = frozenset({Analyser.LARGE_CHANGE})


@dataclass(frozen=True, slots=True)
class Eligibility:
    selection: Selection
    left_out: Mapping[Exclusion, int]
    counted: Counted
    noise_paths: int
    noise_people: int

    @property
    def eligible(self) -> int:
        return self.counted.commits


def eligibility(
    view: ReadView,
    analyser: Analyser,
    settings: AnalyserSettings,
    base: Selection = EVERYTHING,
) -> Eligibility:
    rules = settings.noise_for(analyser)
    found_paths = frozenset(path for path in view.paths() if rules.path_is_noise(path))
    found_people = frozenset(
        person.key for person in view.people() if rules.author_is_noise(person)
    )
    ignored = settings.ignored_commits | base.leave_out_commits
    scope = replace(
        base,
        leave_out_paths=found_paths | base.leave_out_paths,
        leave_out_authors=found_people | base.leave_out_authors,
        leave_out_commits=ignored,
    )
    bulk = frozenset(
        size.commit
        for size in view.commit_sizes(replace(scope, leave_out_paths=frozenset()))
        if analyser not in KEEPS_BULK and (size.files > settings.bulk_files or size.changes_cut)
    )
    selection = replace(scope, leave_out_commits=ignored | bulk)
    counted = view.counted(selection)
    first = view.counted(scope)
    commits = counted.left_out.get(LeftOut.COMMIT, 0)
    ignored_count = first.left_out.get(LeftOut.COMMIT, 0)
    left_out = {
        Exclusion.VISIBILITY: counted.left_out.get(LeftOut.VISIBILITY, 0),
        Exclusion.MERGE: counted.left_out.get(LeftOut.MERGE, 0),
        Exclusion.IGNORED: ignored_count,
        Exclusion.BULK: commits - ignored_count,
        Exclusion.NOISE_AUTHOR: counted.left_out.get(LeftOut.AUTHOR, 0),
        Exclusion.NO_CHANGES: counted.left_out.get(LeftOut.NO_CHANGES, 0),
    }
    return Eligibility(
        selection, MappingProxyType(left_out), counted, len(found_paths), len(found_people)
    )
