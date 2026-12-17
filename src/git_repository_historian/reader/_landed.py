from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from git_repository_historian.models import (
    COMPLETE,
    BaselineResult,
    Certainty,
    CommitEvidence,
    EvidenceClass,
    Gap,
    GapCause,
    LandedEvidence,
    NotComparable,
    NotComparableReason,
    ObjectFormat,
    ObjectType,
    PatchMatch,
    RevertReference,
    Snapshot,
)
from git_repository_historian.reader import _baseline
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._git_input import object_id_lines, revision_lines
from git_repository_historian.reader._objects import ObjectData, header_lines, read_objects
from git_repository_historian.reader._repo_state import boundary_parents, commit_parents
from git_repository_historian.reader.arguments import is_object_id_bytes
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    limit_gap,
    merge_base_gap,
    missing_object_gap,
    partial,
    shallow_gap,
)
from git_repository_historian.reader.errors import (
    BusyError,
    DamagedObjectError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
    ReaderError,
    RequestError,
)
from git_repository_historian.reader.git import (
    PatchIdMode,
    RenameMode,
    cmd_diff_tree_patch,
    cmd_diff_tree_patches_stdin,
    cmd_merge_base_all,
    cmd_patch_id,
    cmd_rev_list,
)

OPERATION = "landed evidence"
BATCH_SIZE = 5000
_OFFSET = re.compile(rb"[+-][0-9]{4}")
_REVERT = re.compile(rb"This reverts commit ([0-9a-f]+)\.?")


@dataclass(frozen=True, slots=True)
class _Commit:
    parents: tuple[str, ...]
    date: datetime
    message: bytes


@dataclass
class _Fingerprints:
    context: RepoContext
    affected: str
    gaps: list[Gap] = field(default_factory=list)
    stopped: bool = False

    def _stop(self, error: ReaderError) -> None:
        if isinstance(error, BusyError):
            raise error
        if isinstance(error, LimitReachedError) and error.limit is not None:
            self.gaps.append(limit_gap(error.limit, self.affected))
        elif isinstance(error, MissingObjectError):
            self.gaps.append(missing_object_gap(self.affected, *_ids(error)))
        elif isinstance(error, DamagedObjectError):
            self.gaps.append(damaged_object_gap(self.affected, *_ids(error)))
        else:
            raise error
        self.stopped = True

    def _failure(self, results: Sequence[tuple[int | None, bytes]], needed: Sequence[str]) -> bool:
        for returncode, stderr in results:
            if returncode != 0:
                self._stop(
                    classify_failure(
                        self.context.runner,
                        operation=OPERATION,
                        returncode=returncode,
                        stderr=stderr,
                        fmt=self.context.object_format,
                        needed=needed,
                    )
                )
                return True
        return False

    def commits(self, ids: Sequence[str], mode: PatchIdMode) -> tuple[dict[str, str], set[str]]:
        fmt = self.context.object_format
        found: dict[str, str] = {}
        covered: set[str] = set()
        for start in range(0, len(ids), BATCH_SIZE):
            if self.stopped:
                break
            batch = ids[start : start + BATCH_SIZE]
            try:
                first, second = self.context.runner.pipeline(
                    cmd_diff_tree_patches_stdin(),
                    cmd_patch_id(mode),
                    operation=OPERATION,
                    stdin=object_id_lines(batch, fmt),
                )
            except LimitReachedError as error:
                self._stop(error)
                break
            results = ((first.returncode, first.stderr), (second.returncode, second.stderr))
            if self._failure(results, batch):
                break
            wanted = set(batch)
            for patch_id, commit in _patch_ids(second.stdout, fmt):
                if commit not in wanted or commit in found:
                    raise ParseError("unexpected patch ID output from Git", operation=OPERATION)
                found[commit] = patch_id
            covered.update(batch)
        return found, covered

    def aggregate(self, tip: str, base: str, mode: PatchIdMode) -> str | None:
        if self.stopped:
            return None
        fmt = self.context.object_format
        try:
            first, second = self.context.runner.pipeline(
                cmd_diff_tree_patch(tip, base, renames=RenameMode.OFF),
                cmd_patch_id(mode),
                operation=OPERATION,
            )
        except LimitReachedError as error:
            self._stop(error)
            return None
        results = ((first.returncode, first.stderr), (second.returncode, second.stderr))
        if self._failure(results, (tip, base)):
            return None
        pairs = _patch_ids(second.stdout, fmt)
        if not pairs:
            return None
        if len(pairs) != 1 or pairs[0][1] != "0" * fmt.hex_length:
            raise ParseError("unexpected patch ID output from Git", operation=OPERATION)
        return pairs[0][0]


def _ids(error: ReaderError) -> tuple[str, ...]:
    return () if error.object_id is None else (error.object_id,)


def _patch_ids(output: bytes, fmt: ObjectFormat) -> list[tuple[str, str]]:
    if not output:
        return []
    if not output.endswith(b"\n"):
        raise ParseError("unexpected patch ID output from Git", operation=OPERATION)
    pairs: list[tuple[str, str]] = []
    for line in output[:-1].split(b"\n"):
        parts = line.split(b" ")
        if len(parts) != 2 or not all(
            len(part) == fmt.hex_length and is_object_id_bytes(part) for part in parts
        ):
            raise ParseError("unexpected patch ID output from Git", operation=OPERATION)
        pairs.append((parts[0].decode("ascii"), parts[1].decode("ascii")))
    return pairs


def _object_lines(output: bytes, fmt: ObjectFormat) -> tuple[str, ...]:
    lines = output.split(b"\n")
    if lines[-1] != b"":
        raise ParseError("unexpected commit list from Git", operation=OPERATION)
    lines.pop()
    if any(len(line) != fmt.hex_length or not is_object_id_bytes(line) for line in lines):
        raise ParseError("unexpected commit list from Git", operation=OPERATION)
    return tuple(dict.fromkeys(line.decode("ascii") for line in lines))


def _rev_list(
    context: RepoContext, include: Sequence[str], exclude: Sequence[str]
) -> tuple[str, ...]:
    fmt = context.object_format
    output = bytearray()
    with context.runner.stream(
        cmd_rev_list(),
        operation=OPERATION,
        stdin=[revision_lines(include, fmt, exclude)],
    ) as stream:
        for chunk in stream:
            output += chunk
        returncode = stream.returncode
        stderr = stream.stderr
    if returncode != 0:
        raise classify_failure(
            context.runner,
            operation=OPERATION,
            returncode=returncode,
            stderr=stderr,
            fmt=fmt,
            needed=(*include, *exclude),
        )
    return _object_lines(bytes(output), fmt)


def _merge_bases(context: RepoContext, first: str, second: str) -> tuple[str, ...]:
    result = run_checked(
        context.runner,
        cmd_merge_base_all(first, second),
        operation=OPERATION,
        fmt=context.object_format,
        needed=(first, second),
        accept=(0, 1),
    )
    if result.returncode == 1:
        if result.stdout.strip():
            raise ParseError("unexpected merge base output from Git", operation=OPERATION)
        return ()
    bases = _object_lines(result.stdout, context.object_format)
    if not bases:
        raise ParseError("unexpected merge base output from Git", operation=OPERATION)
    return bases


def _committer_date(lines: Iterable[bytes]) -> datetime:
    for line in lines:
        if not line.startswith(b"committer "):
            continue
        parts = line.rsplit(b" ", 2)
        if len(parts) == 3 and parts[1].isdigit() and _OFFSET.fullmatch(parts[2]):
            sign = -1 if parts[2][:1] == b"-" else 1
            minutes = int(parts[2][1:3]) * 60 + int(parts[2][3:5])
            zone = timezone(timedelta(minutes=sign * minutes))
            try:
                return datetime.fromtimestamp(int(parts[1]), tz=zone)
            except (OverflowError, OSError, ValueError):
                break
        break
    raise ParseError("commit has no readable committer date", operation=OPERATION)


def _read_commit(item: ObjectData) -> _Commit:
    if not item.present:
        raise MissingObjectError(
            "a listed commit is not available here", operation=OPERATION, object_id=item.object_id
        )
    if item.type is not ObjectType.COMMIT:
        raise ParseError("a listed object is not a commit", operation=OPERATION)
    parsed = header_lines(item.data)
    if parsed is None:
        if not item.complete:
            raise ParseError("commit header is incomplete", operation=OPERATION)
        lines, message = item.data.split(b"\n"), b""
    else:
        lines, message = parsed[0], item.data[parsed[1] :]
    parents = commit_parents(item, operation=OPERATION)
    return _Commit(parents, _committer_date(lines), message)


def _read_commits(context: RepoContext, ids: Iterable[str]) -> dict[str, _Commit]:
    objects = read_objects(
        context.runner,
        ids,
        context.object_format,
        keep=context.limits.message_bytes,
        operation=OPERATION,
    )
    return {oid: _read_commit(item) for oid, item in objects.items()}


def _reverted(message: bytes, fmt: ObjectFormat) -> list[str]:
    found: list[str] = []
    for line in message.split(b"\n"):
        match = _REVERT.fullmatch(line.rstrip(b"\r"))
        if match is not None and len(match.group(1)) == fmt.hex_length:
            found.append(match.group(1).decode("ascii"))
    return found


def _index(fingerprints: dict[str, str]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for commit, patch_id in fingerprints.items():
        index.setdefault(patch_id, []).append(commit)
    return index


def _ordered(matches: Iterable[PatchMatch]) -> tuple[PatchMatch, ...]:
    unique: dict[str, PatchMatch] = {}
    for match in matches:
        unique.setdefault(match.commit, match)
    return tuple(sorted(unique.values(), key=lambda m: (m.date, m.commit)))


def _choose(
    context: RepoContext, snapshot: Snapshot, baseline: BaselineResult | str | None
) -> BaselineResult:
    if isinstance(baseline, BaselineResult):
        return baseline
    return _baseline.choose_baseline(context, snapshot, baseline)


def landed_evidence(
    context: RepoContext,
    snapshot: Snapshot,
    branch: str,
    baseline: BaselineResult | str | None,
) -> LandedEvidence:
    chosen = _choose(context, snapshot, baseline)
    if chosen.commit is None:
        raise RequestError("the baseline does not point to a commit", operation=OPERATION)
    base = chosen.commit
    fmt = context.object_format
    tip = _baseline.resolve_in_snapshot(context, snapshot, branch, operation=OPERATION)
    affected = f"branch {tip}"
    merge_bases = _merge_bases(context, base, tip)
    unique = _rev_list(context, (tip,), (base,))
    branch_commits = _rev_list(context, (tip,), merge_bases) if merge_bases else unique
    search = _rev_list(context, (base,), merge_bases) if merge_bases else ()
    unique_set = set(unique)
    commits = _read_commits(context, (*unique, *search))

    gaps: list[Gap] = []
    if len(merge_bases) != 1:
        gaps.append(merge_base_gap(affected, *merge_bases))
    shallow = boundary_parents(context, snapshot.shallow_boundary)
    if shallow.missing_parents or shallow.missing_boundary:
        gaps.append(shallow_gap(affected, *shallow.missing_parents, *shallow.missing_boundary))
    boundary = set(snapshot.shallow_boundary)
    touched = [oid for oid in (*unique, *search) if oid in boundary]
    if touched and not any(g.cause is GapCause.SHALLOW_BOUNDARY for g in gaps):
        gaps.append(shallow_gap(affected, *touched))

    def excluded(oid: str) -> NotComparableReason | None:
        parents = commits[oid].parents
        if len(parents) > 1:
            return NotComparableReason.MERGE
        if oid in boundary:
            return NotComparableReason.SHALLOW_BOUNDARY
        return None

    reasons: dict[str, NotComparableReason] = {}
    for oid in unique:
        reason = excluded(oid)
        if reason is not None:
            reasons[oid] = reason
    candidates = [oid for oid in unique if oid not in reasons]
    search_candidates = [oid for oid in search if excluded(oid) is None]

    prints = _Fingerprints(context, affected)
    verbatim, covered = prints.commits((*candidates, *search_candidates), PatchIdMode.VERBATIM)
    for oid in candidates:
        if oid in covered and oid not in verbatim:
            reasons[oid] = NotComparableReason.EMPTY
    baseline_verbatim = {oid: verbatim[oid] for oid in search_candidates if oid in verbatim}
    verbatim_index = _index(baseline_verbatim)

    def matches_for(patch_id: str, index: dict[str, list[str]], stable: bool) -> list[PatchMatch]:
        return [PatchMatch(c, commits[c].date, stable) for c in index.get(patch_id, [])]

    found: dict[str, list[PatchMatch]] = {}
    for oid in candidates:
        if oid in verbatim:
            hits = matches_for(verbatim[oid], verbatim_index, False)
            if hits:
                found[oid] = hits

    stable_index: dict[str, list[str]] | None = None

    def stable_baseline(extra: Sequence[str]) -> tuple[dict[str, str], dict[str, list[str]]]:
        nonlocal stable_index
        ids = [*extra, *(search_candidates if stable_index is None else [])]
        values, _ = prints.commits(ids, PatchIdMode.STABLE) if ids else ({}, set())
        if stable_index is None:
            stable_index = _index({c: values[c] for c in search_candidates if c in values})
        return values, stable_index

    unmatched = [oid for oid in candidates if oid in verbatim and oid not in found]
    if unmatched and search_candidates and not prints.stopped:
        stable_values, index = stable_baseline(unmatched)
        for oid in unmatched:
            if oid in stable_values:
                hits = matches_for(stable_values[oid], index, True)
                if hits:
                    found[oid] = hits

    complete = not gaps and not prints.stopped
    evidence: dict[str, EvidenceClass] = {}
    for oid in unique:
        if oid in found:
            evidence[oid] = EvidenceClass.PATCH_MATCH
        elif oid in reasons or oid not in verbatim:
            evidence[oid] = EvidenceClass.UNKNOWN
        else:
            evidence[oid] = EvidenceClass.NO_MATCH_FOUND if complete else EvidenceClass.UNKNOWN

    branch_evidence: EvidenceClass
    branch_matches: tuple[PatchMatch, ...] = ()
    aggregate: tuple[PatchMatch, ...] = ()
    if unique and len(merge_bases) == 1 and search_candidates:
        whole = prints.aggregate(tip, merge_bases[0], PatchIdMode.VERBATIM)
        if whole is not None:
            aggregate = _ordered(matches_for(whole, verbatim_index, False))
        if not aggregate and whole is not None and not prints.stopped:
            whole_stable = prints.aggregate(tip, merge_bases[0], PatchIdMode.STABLE)
            if whole_stable is not None and not prints.stopped:
                _, index = stable_baseline(())
                aggregate = _ordered(matches_for(whole_stable, index, True))
    comparable = [oid for oid in unique if oid not in reasons]
    if not unique:
        branch_evidence = EvidenceClass.ANCESTOR
    elif aggregate:
        branch_evidence = EvidenceClass.AGGREGATE_PATCH_MATCH
        branch_matches = aggregate
    elif (
        comparable
        and all(evidence[oid] is EvidenceClass.PATCH_MATCH for oid in comparable)
        and not any(evidence[oid] is EvidenceClass.UNKNOWN for oid in unique)
    ):
        branch_evidence = EvidenceClass.PATCH_MATCH
        branch_matches = _ordered(m for oid in comparable for m in found[oid])
    elif prints.stopped or gaps or any(e is EvidenceClass.UNKNOWN for e in evidence.values()):
        branch_evidence = EvidenceClass.UNKNOWN
    else:
        branch_evidence = EvidenceClass.NO_MATCH_FOUND

    matched_baseline = {m.commit for hits in found.values() for m in hits}
    matched_baseline.update(m.commit for m in branch_matches)
    targets = set(branch_commits) | matched_baseline
    reverts: list[RevertReference] = []
    reverting: dict[str, list[str]] = {}
    for oid in (*unique, *search):
        for reverted in _reverted(commits[oid].message, fmt):
            if reverted in targets:
                reference = RevertReference(oid, reverted)
                if reference not in reverts:
                    reverts.append(reference)
                    reverting.setdefault(reverted, []).append(oid)

    def reverted_by(oid: str) -> tuple[str, ...]:
        related = [oid, *(m.commit for m in found.get(oid, []))]
        return tuple(dict.fromkeys(r for c in related for r in reverting.get(c, [])))

    results = tuple(
        CommitEvidence(
            commit=oid,
            evidence=evidence[oid] if oid in unique_set else EvidenceClass.ANCESTOR,
            matches=_ordered(found.get(oid, [])),
            reverted_by=reverted_by(oid),
        )
        for oid in branch_commits
    )
    all_gaps = [*gaps, *prints.gaps]
    certainty: Certainty = partial(*all_gaps) if all_gaps else COMPLETE
    return LandedEvidence(
        branch=branch,
        baseline=base,
        merge_bases=merge_bases,
        commits=results,
        branch_evidence=branch_evidence,
        branch_matches=branch_matches,
        not_comparable=tuple(NotComparable(oid, reasons[oid]) for oid in unique if oid in reasons),
        reverts=tuple(reverts),
        certainty=certainty,
        warnings=chosen.warnings,
    )
