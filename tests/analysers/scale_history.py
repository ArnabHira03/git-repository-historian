from __future__ import annotations

import random
import subprocess
from dataclasses import dataclass
from pathlib import Path

BASE_EPOCH = 1_500_000_000
STEP_SECONDS = 3 * 60 * 60
STAGES = 4
ERA = 2_500
OTHERS = 30
BRANCH_EVERY = 250
BRANCH_LENGTH = 8
TAG_EVERY = 500
RENAME_EVERY = 40
REVERT_EVERY = 150
MANIFEST_EVERY = 300
LARGE_EVERY = 500
BULK_EVERY = 2_000
RESTRUCTURE_EVERY = 2_500
LARGE_FILES = 30
BULK_FILES = 80
RESTRUCTURE_FILES = 12
FOLDER = "src/d0"


@dataclass(frozen=True)
class HistoryShape:
    commits: int
    merges: int
    tags: int
    renames: int
    reverts: int
    manifests: int
    large: int
    bulk: int
    restructures: int
    authors: int


def _data(text: str) -> bytes:
    raw = text.encode()
    return b"data %d\n" % len(raw) + raw + b"\n"


def _git(env: dict[str, str], *args: str, input: bytes | None = None) -> str:
    done = subprocess.run(["git", *args], env=env, input=input, capture_output=True, check=True)
    return done.stdout.decode()


class _Writer:
    def __init__(self, count: int) -> None:
        self.count = count
        self.rng = random.Random(count)
        self.groups = {
            f"src/d{a}/s{b}": [f"src/d{a}/s{b}/f{c}.py" for c in range(10)]
            for a in range(8)
            for b in range(6)
        }
        self.mark = 0
        self.main = 0
        self.out: list[bytes] = []
        self.landed: list[int] = []
        self.merges = self.tags = self.renames = self.reverts = 0
        self.manifests = self.large = self.bulk = self.restructures = 0
        self.branches = 0
        self.used: set[str] = set()

    def files(self) -> list[str]:
        return [name for group in self.groups.values() for name in group]

    def author(self) -> str:
        era = self.mark // ERA
        number = era if self.rng.random() < 0.55 else 100 + self.rng.randrange(OTHERS)
        name = f"Person {number}"
        self.used.add(name)
        return f"{name} <person{number}@example.com>"

    def modify(self, name: str) -> bytes:
        size = self.rng.randint(3, 14)
        body = "".join(f"{name} line {n} rev {self.mark}\n" for n in range(size))
        return b"M 100644 inline " + name.encode() + b"\n" + _data(body)

    def commit(self, ref: str, parents: list[int], ops: list[bytes], message: str) -> int:
        self.mark += 1
        stamp = b"%s %d +0000\n" % (
            self.author().encode(),
            BASE_EPOCH + self.mark * STEP_SECONDS,
        )
        self.out.append(b"commit %s\nmark :%d\n" % (ref.encode(), self.mark))
        self.out.append(b"author " + stamp + b"committer " + stamp + _data(message))
        if parents:
            self.out.append(b"from :%d\n" % parents[0])
        for parent in parents[1:]:
            self.out.append(b"merge :%d\n" % parent)
        self.out.extend(ops)
        self.out.append(b"\n")
        return self.mark

    def root(self) -> None:
        ops = [self.modify(name) for name in self.files()]
        ops.append(self.modify("pyproject.toml"))
        self.main = self.commit("refs/heads/main", [], ops, "root")

    def branch(self) -> None:
        self.branches += 1
        ref = f"refs/heads/side-{self.branches}"
        side = self.main
        group = self.rng.choice(list(self.groups.values()))
        touched: dict[str, bytes] = {}
        for step in range(BRANCH_LENGTH):
            name = group[step % len(group)]
            touched[name] = self.modify(name)
            side = self.commit(ref, [side], [touched[name]], f"side {self.branches} {step}")
        self.main = self.commit(
            "refs/heads/main",
            [self.main, side],
            list(touched.values()),
            f"merge side-{self.branches}",
        )
        self.merges += 1

    def rename(self) -> bytes:
        key = self.rng.choice(list(self.groups))
        group = self.groups[key]
        index = self.rng.randrange(len(group))
        old = group[index]
        new = f"{key}/r{self.mark}.py"
        group[index] = new
        self.renames += 1
        return b"R " + old.encode() + b" " + new.encode() + b"\n"

    def restructure(self) -> list[bytes]:
        key = self.rng.choice([name for name in self.groups if not name.startswith(FOLDER)])
        group = self.groups.pop(key)
        moved = f"{key}m{self.mark}"
        ops: list[bytes] = []
        names: list[str] = []
        for name in group[:RESTRUCTURE_FILES]:
            new = f"{moved}/{name.rsplit('/', 1)[1]}"
            ops.append(b"R " + name.encode() + b" " + new.encode() + b"\n")
            names.append(new)
        self.groups[moved] = names + group[RESTRUCTURE_FILES:]
        self.restructures += 1
        return ops

    def wide(self, count: int) -> list[bytes]:
        return [self.modify(name) for name in self.rng.sample(self.files(), count)]

    def ordinary(self, marks: dict[int, str]) -> None:
        number = self.mark + 1
        ops: list[bytes] = []
        message = f"change {number}"
        if number % RESTRUCTURE_EVERY == 0:
            ops = self.restructure()
            message = f"move folder {number}"
        elif number % BULK_EVERY == 0:
            ops = self.wide(BULK_FILES)
            self.bulk += 1
        elif number % LARGE_EVERY == 0:
            ops = self.wide(LARGE_FILES)
            self.large += 1
        else:
            if number % RENAME_EVERY == 0:
                ops.append(self.rename())
            group = self.rng.choice(list(self.groups.values()))
            for name in self.rng.sample(group, self.rng.randint(1, 4)):
                ops.append(self.modify(name))
            if number % MANIFEST_EVERY == 0:
                ops.append(self.modify("pyproject.toml"))
                self.manifests += 1
            known = [mark for mark in self.landed if mark in marks]
            if number % REVERT_EVERY == 0 and known:
                target = marks[self.rng.choice(known)]
                message = f"Revert change\n\nThis reverts commit {target}."
                self.reverts += 1
        self.main = self.commit("refs/heads/main", [self.main], ops, message)
        self.landed.append(self.main)
        if self.main % TAG_EVERY == 0:
            self.tags += 1
            self.out.append(b"tag v1.%d.0\nfrom :%d\n" % (self.tags, self.main))
            self.out.append(
                b"tagger Release <release@example.com> %d +0000\n"
                % (BASE_EPOCH + self.main * STEP_SECONDS)
            )
            self.out.append(_data(f"release 1.{self.tags}.0"))

    def stage(self, until: int, marks: dict[int, str]) -> None:
        while self.mark < until:
            remaining = until - self.mark
            if self.mark % BRANCH_EVERY == 0 and remaining > BRANCH_LENGTH + 1 and self.mark:
                self.branch()
            else:
                self.ordinary(marks)

    def take(self) -> bytes:
        stream = b"".join(self.out)
        self.out = []
        return stream


def _read_marks(path: Path) -> dict[int, str]:
    found: dict[int, str] = {}
    for line in path.read_text().splitlines():
        mark, sha = line.split(" ")
        found[int(mark[1:])] = sha
    return found


def generate_history(path: Path, count: int, env: dict[str, str]) -> HistoryShape:
    _git(env, "init", "-q", str(path))
    writer = _Writer(count)
    marks_file = path.parent / f"{path.name}.marks"
    marks: dict[int, str] = {}
    writer.root()
    for stage in range(1, STAGES + 1):
        writer.stage(count * stage // STAGES, marks)
        command = ["-C", str(path), "fast-import", "--quiet", f"--export-marks={marks_file}"]
        if marks:
            command.append(f"--import-marks={marks_file}")
        _git(env, *command, input=writer.take())
        marks = _read_marks(marks_file)
    _git(env, "-C", str(path), "symbolic-ref", "HEAD", "refs/heads/main")
    return HistoryShape(
        commits=writer.mark,
        merges=writer.merges,
        tags=writer.tags,
        renames=writer.renames,
        reverts=writer.reverts,
        manifests=writer.manifests,
        large=writer.large,
        bulk=writer.bulk,
        restructures=writer.restructures,
        authors=len(writer.used),
    )
