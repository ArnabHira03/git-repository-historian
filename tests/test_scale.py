from __future__ import annotations

import random
import subprocess
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from git_repository_historian.models import CommitDetail, Completeness
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import isolated_git_env

pytestmark = pytest.mark.slow

BASE_EPOCH = 1_600_000_000
IDENTITY = b"Test <test@example.com>"
BRANCH_EVERY = 250
BRANCH_LENGTH = 10
TAG_EVERY = 1000
RENAME_EVERY = 40
NULL_ID = b"0" * 40


@dataclass(frozen=True)
class Shape:
    commits: int
    merges: int
    branches: int
    tags: int
    renames: int


@dataclass(frozen=True)
class Built:
    path: Path
    env: dict[str, str]
    shape: Shape


@dataclass(frozen=True)
class Outcome:
    delivered: int
    summary_delivered: int
    unique: int
    completeness: Completeness
    seconds: float


def git(env: dict[str, str], *args: str, input: bytes | None = None) -> str:
    done = subprocess.run(["git", *args], env=env, input=input, capture_output=True, check=True)
    return done.stdout.decode()


def data(text: str) -> bytes:
    raw = text.encode()
    return b"data %d\n" % len(raw) + raw + b"\n"


def generate(path: Path, count: int, env: dict[str, str]) -> Shape:
    git(env, "init", "-q", str(path))
    rng = random.Random(count)
    files = [f"src/d{a}/s{b}/f{c}.txt" for a in range(8) for b in range(6) for c in range(6)]
    out: list[bytes] = []
    mark = 0
    merges = branches = tags = renames = 0

    def commit(ref: str, parents: list[int], ops: list[bytes], message: str) -> int:
        nonlocal mark
        mark += 1
        stamp = b"%s %d +0000\n" % (IDENTITY, BASE_EPOCH + mark * 60)
        out.append(b"commit %s\nmark :%d\n" % (ref.encode(), mark))
        out.append(b"author " + stamp + b"committer " + stamp + data(message))
        if parents:
            out.append(b"from :%d\n" % parents[0])
        for parent in parents[1:]:
            out.append(b"merge :%d\n" % parent)
        out.extend(ops)
        out.append(b"\n")
        return mark

    def modify(name: str, revision: int) -> bytes:
        body = "".join(f"{name} line {n} rev {revision}\n" for n in range(rng.randint(3, 12)))
        return b"M 100644 inline " + name.encode() + b"\n" + data(body)

    main = commit("refs/heads/main", [], [modify(name, 0) for name in files], "root")
    while mark < count:
        remaining = count - mark
        if mark % BRANCH_EVERY == 0 and remaining > BRANCH_LENGTH + 1:
            branches += 1
            ref = f"refs/heads/side-{branches}"
            side = main
            touched: dict[str, bytes] = {}
            for step in range(BRANCH_LENGTH):
                name = f"side/b{branches}/n{step % 4}.txt"
                op = modify(name, step)
                touched[name] = op
                side = commit(ref, [side], [op], f"side {branches} step {step}")
            main = commit(
                "refs/heads/main",
                [main, side],
                list(touched.values()),
                f"merge side-{branches}",
            )
            merges += 1
            if branches % 3 == 0:
                out.append(b"reset %s\nfrom %s\n\n" % (ref.encode(), NULL_ID))
            continue
        ops: list[bytes] = []
        if mark % RENAME_EVERY == 0:
            index = rng.randrange(len(files))
            old = files[index]
            new = f"src/d{rng.randrange(8)}/moved/r{mark}.txt"
            files[index] = new
            ops.append(b"R " + old.encode() + b" " + new.encode() + b"\n")
            renames += 1
        for name in rng.sample(files, rng.randint(1, 3)):
            ops.append(modify(name, mark))
        main = commit("refs/heads/main", [main], ops, f"change {mark}")
        if mark % TAG_EVERY == 0:
            tags += 1
            if tags % 2:
                out.append(b"tag v%d\nfrom :%d\n" % (tags, main))
                out.append(b"tagger %s %d +0000\n" % (IDENTITY, BASE_EPOCH + mark * 60))
                out.append(data(f"release {tags}"))
            else:
                out.append(b"reset refs/tags/light-%d\nfrom :%d\n\n" % (tags, main))
    git(env, "-C", str(path), "fast-import", "--quiet", input=b"".join(out))
    git(env, "-C", str(path), "symbolic-ref", "HEAD", "refs/heads/main")
    return Shape(commits=mark, merges=merges, branches=branches, tags=tags, renames=renames)


def build(factory: pytest.TempPathFactory, count: int) -> Built:
    base = factory.mktemp(f"scale-{count}")
    env = isolated_git_env(base / "home")
    started = time.perf_counter()
    shape = generate(base / "repo", count, env)
    print(f"\n[scale] generated {count} commits in {time.perf_counter() - started:.2f}s: {shape}")
    return Built(base / "repo", env, shape)


def clone(built: Built, factory: pytest.TempPathFactory, name: str, spec: str) -> Path:
    git(built.env, "-C", str(built.path), "config", "uploadpack.allowFilter", "true")
    dst = factory.mktemp(name) / "clone"
    git(
        built.env,
        "clone",
        "-q",
        "--no-checkout",
        f"--filter={spec}",
        f"file://{built.path}",
        str(dst),
    )
    return dst


def rev_count(env: dict[str, str], path: Path) -> int:
    return int(git(env, "-C", str(path), "rev-list", "--count", "--all").strip())


def read_all(path: Path, detail: CommitDetail) -> Outcome:
    reader = LocalGitReader(path)
    shas: set[str] = set()
    delivered = 0
    started = time.perf_counter()
    with reader.commits(reader.snapshot(), detail=detail) as stream:
        for commit in stream:
            delivered += 1
            shas.add(commit.sha)
    seconds = time.perf_counter() - started
    summary = stream.summary
    assert summary is not None
    return Outcome(delivered, summary.delivered, len(shas), summary.certainty.completeness, seconds)


def peak_memory(path: Path, detail: CommitDetail) -> tuple[int, int, float]:
    tracemalloc.start()
    started = time.perf_counter()
    reader = LocalGitReader(path)
    delivered = 0
    with reader.commits(reader.snapshot(), detail=detail) as stream:
        for _ in stream:
            delivered += 1
    seconds = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return delivered, peak, seconds


Recorder = Callable[[str, object], None]


def report(record_property: Recorder, name: str, value: object) -> None:
    record_property(name, value)
    print(f"\n[scale] {name} = {value}")


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> Built:
    return build(tmp_path_factory, 2_000)


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Built:
    return build(tmp_path_factory, 20_000)


def test_generated_shape(large: Built) -> None:
    assert large.shape.commits == 20_000
    assert rev_count(large.env, large.path) == 20_000
    assert large.shape.merges > 50
    assert large.shape.tags >= 10
    assert large.shape.renames > 100


@pytest.mark.parametrize("detail", [CommitDetail.FULL, CommitDetail.FILES])
def test_reads_every_commit(large: Built, detail: CommitDetail, record_property: Recorder) -> None:
    outcome = read_all(large.path, detail)
    report(record_property, f"read_20000_{detail.name}_seconds", round(outcome.seconds, 3))
    expected = rev_count(large.env, large.path)
    assert outcome.delivered == expected
    assert outcome.summary_delivered == expected
    assert outcome.unique == expected
    assert outcome.completeness is Completeness.COMPLETE


def test_peak_memory_is_flat(small: Built, large: Built, record_property: Recorder) -> None:
    small_count, small_peak, small_seconds = peak_memory(small.path, CommitDetail.FULL)
    large_count, large_peak, large_seconds = peak_memory(large.path, CommitDetail.FULL)
    report(record_property, "peak_2000_bytes", small_peak)
    report(record_property, "peak_20000_bytes", large_peak)
    report(record_property, "traced_2000_seconds", round(small_seconds, 3))
    report(record_property, "traced_20000_seconds", round(large_seconds, 3))
    assert small_count == 2_000
    assert large_count == 20_000
    assert large_peak <= 1.5 * small_peak


@pytest.mark.parametrize(
    ("spec", "detail"),
    [
        ("blob:none", CommitDetail.FULL),
        ("tree:0", CommitDetail.FULL),
        ("tree:0", CommitDetail.FILES),
    ],
)
def test_partial_clone_delivers_every_commit_once(
    large: Built,
    tmp_path_factory: pytest.TempPathFactory,
    record_property: Recorder,
    spec: str,
    detail: CommitDetail,
) -> None:
    path = clone(large, tmp_path_factory, f"clone-{spec.replace(':', '-')}", spec)
    expected = rev_count(large.env, path)
    outcome = read_all(path, detail)
    label = spec.replace(":", "_").replace("-", "_")
    report(record_property, f"clone_{label}_{detail.name}_seconds", round(outcome.seconds, 3))
    report(record_property, f"clone_{label}_{detail.name}_completeness", outcome.completeness.name)
    assert expected == rev_count(large.env, large.path)
    assert outcome.delivered == expected
    assert outcome.summary_delivered == expected
    assert outcome.unique == expected
