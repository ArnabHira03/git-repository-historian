from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NoReturn

from git_repository_historian.models import RefusedReference
from git_repository_historian.reader.errors import AccessRefusedError, NotARepositoryError
from git_repository_historian.reader.limits import Limits

ConfigReader = Callable[[Path], Sequence[tuple[str, bytes]]]

OPERATION = "access check"


class ReferenceKind(StrEnum):
    GIT_DIR = "gitdir"
    COMMON_DIR = "commondir"
    ALTERNATES = "alternates"
    INCLUDE = "include"
    SYMLINK = "symlink"
    CORE_WORKTREE = "core.worktree"
    ATTRIBUTES_FILE = "core.attributesFile"
    MAILMAP_FILE = "mailmap.file"
    BLAME_IGNORE_REVS_FILE = "blame.ignoreRevsFile"
    DIFF_ORDER_FILE = "diff.orderFile"
    REF_STORAGE = "extensions.refStorage"
    SPECIAL_FILE = "special_file"
    UNREADABLE = "unreadable"
    TOO_LARGE = "too_large"


@dataclass(frozen=True, slots=True)
class AccessReport:
    top: Path
    git_dir: Path
    common_dir: Path
    object_dirs: tuple[Path, ...]
    config_files: tuple[Path, ...]


_PATH_SETTINGS = {
    "core.attributesfile": ReferenceKind.ATTRIBUTES_FILE,
    "mailmap.file": ReferenceKind.MAILMAP_FILE,
    "blame.ignorerevsfile": ReferenceKind.BLAME_IGNORE_REVS_FILE,
    "diff.orderfile": ReferenceKind.DIFF_ORDER_FILE,
}
_OPTIONAL_PREFIX = ":(optional)"
_UNCERTAIN_PREFIXES = ("~", "%(")
_REF_FORMATS = frozenset({"files", "reftable"})
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def check_access(
    top: Path, allowed: Sequence[Path], read_config: ConfigReader, *, limits: Limits
) -> AccessReport:
    return _Checker(top, allowed, read_config, limits).run()


def _real(path: str | os.PathLike[str]) -> Path | None:
    try:
        return Path(os.path.realpath(path, strict=True))
    except (FileNotFoundError, NotADirectoryError):
        return Path(os.path.realpath(path))
    except (OSError, ValueError):
        return None


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except OSError:
        return None


def _readlink(path: Path) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return os.fspath(path)


def _is_special(mode: int) -> bool:
    return stat.S_ISFIFO(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode)


def _looks_like_git_dir(folder: Path) -> bool:
    if _lstat(folder / "HEAD") is None:
        return False
    if _lstat(folder / "commondir") is not None:
        return True
    return _lstat(folder / "objects") is not None and _lstat(folder / "refs") is not None


def _setting_name(key: str) -> tuple[str, str]:
    first = key.find(".")
    last = key.rfind(".")
    if first < 0:
        return key.lower(), ""
    return key[:first].lower(), key[last + 1 :].lower()


def _candidates(value: str) -> list[str]:
    found = [value]
    if value.startswith(_OPTIONAL_PREFIX):
        found.insert(0, value[len(_OPTIONAL_PREFIX) :])
    return [item for item in found if item]


def _strip_line_end(data: bytes) -> bytes:
    return data.rstrip(b"\r\n")


class _Checker:
    def __init__(
        self,
        top: Path,
        allowed: Sequence[Path],
        read_config: ConfigReader,
        limits: Limits,
    ) -> None:
        top_real = _real(os.path.abspath(top))
        if top_real is None or not top_real.is_dir():
            raise NotARepositoryError("repository folder not found", operation=OPERATION)
        self.top = top_real
        self.roots: list[Path] = [top_real]
        for entry in allowed:
            real = _real(os.path.abspath(entry))
            if real is not None and real not in self.roots:
                self.roots.append(real)
        self.read_config = read_config
        self.cap = limits.small_file_bytes
        self.refusals: list[RefusedReference] = []
        self.walked: set[Path] = set()
        self.object_dirs: list[Path] = []
        self.config_files: list[Path] = []
        self.config_seen: set[Path] = set()

    def run(self) -> AccessReport:
        git_dir = self.locate_git_dir()
        if git_dir is None:
            raise self.refused()
        common_dir = self.locate_common_dir(git_dir)
        if common_dir is None:
            raise self.refused()
        self.walk(git_dir)
        self.walk(common_dir)
        objects = self.follow(common_dir / "objects")
        if objects is None:
            raise self.refused()
        if not objects.is_dir() or _lstat(common_dir / "refs") is None:
            if self.refusals:
                raise self.refused()
            raise NotARepositoryError("repository is missing objects or refs", operation=OPERATION)
        self.scan_objects(objects)
        self.scan_configs(git_dir, common_dir)
        if self.refusals:
            raise self.refused()
        return AccessReport(
            top=self.top,
            git_dir=git_dir,
            common_dir=common_dir,
            object_dirs=tuple(self.object_dirs),
            config_files=tuple(self.config_files),
        )

    def refused(self) -> AccessRefusedError:
        count = len(self.refusals)
        return AccessRefusedError(
            f"repository refers to {count} location(s) outside the authorised folders",
            tuple(self.refusals),
            operation=OPERATION,
        )

    def refuse(self, kind: ReferenceKind, source: str | Path, destination: str | Path) -> None:
        reference = RefusedReference(kind.value, os.fspath(source), os.fspath(destination))
        if reference not in self.refusals:
            self.refusals.append(reference)

    def inside(self, real: Path) -> bool:
        parts = real.parts
        return any(parts[: len(root.parts)] == root.parts for root in self.roots)

    def admit(
        self, kind: ReferenceKind, source: Path, destination: Path | None, raw: str
    ) -> Path | None:
        if destination is None:
            self.refuse(kind, source, raw)
            return None
        if self.inside(destination):
            return destination
        self.refuse(kind, source, destination)
        return None

    def resolve(
        self, kind: ReferenceKind, source: Path, value: str, bases: Iterable[Path]
    ) -> list[tuple[Path, Path]]:
        accepted: list[tuple[Path, Path]] = []
        base_list = list(dict.fromkeys(bases))
        for candidate in _candidates(value):
            if candidate.startswith(_UNCERTAIN_PREFIXES):
                self.refuse(kind, source, candidate)
                continue
            if os.path.isabs(candidate):
                targets = [candidate]
            else:
                targets = [os.path.join(base, candidate) for base in base_list]
            for target in targets:
                destination = self.admit(kind, source, _real(target), target)
                if destination is not None:
                    accepted.append((Path(target), destination))
        return accepted

    def follow(self, path: Path) -> Path | None:
        info = _lstat(path)
        if info is None:
            return path
        if stat.S_ISLNK(info.st_mode):
            return self.admit(ReferenceKind.SYMLINK, path, _real(path), _readlink(path))
        return path

    def read_small(self, path: Path) -> bytes | None:
        real = self.follow(path)
        if real is None:
            return None
        info = _lstat(real)
        if info is None:
            self.refuse(ReferenceKind.UNREADABLE, path, real)
            return None
        if not stat.S_ISREG(info.st_mode):
            self.refuse(ReferenceKind.SPECIAL_FILE, path, real)
            return None
        if info.st_size > self.cap:
            self.refuse(ReferenceKind.TOO_LARGE, path, real)
            return None
        try:
            fd = os.open(real, os.O_RDONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC)
        except OSError:
            self.refuse(ReferenceKind.UNREADABLE, path, real)
            return None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                self.refuse(ReferenceKind.SPECIAL_FILE, path, real)
                return None
            chunks: list[bytes] = []
            size = 0
            while size <= self.cap:
                chunk = os.read(fd, self.cap + 1 - size)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
        except OSError:
            self.refuse(ReferenceKind.UNREADABLE, path, real)
            return None
        finally:
            os.close(fd)
        if size > self.cap:
            self.refuse(ReferenceKind.TOO_LARGE, path, real)
            return None
        return b"".join(chunks)

    def locate_git_dir(self) -> Path | None:
        dot = self.top / ".git"
        info = _lstat(dot)
        if info is None:
            if _looks_like_git_dir(self.top):
                self.reject_inner_git_dir()
                return self.top
            self.reject_subfolder()
        mode = info.st_mode
        if stat.S_ISLNK(mode):
            destination = self.admit(ReferenceKind.GIT_DIR, dot, _real(dot), _readlink(dot))
        elif stat.S_ISDIR(mode):
            destination = dot
        elif stat.S_ISREG(mode):
            destination = self.read_git_file(dot)
        else:
            self.refuse(ReferenceKind.SPECIAL_FILE, dot, dot)
            return None
        if destination is None:
            return None
        if not destination.is_dir() or not _looks_like_git_dir(destination):
            raise NotARepositoryError("the .git entry is not a Git folder", operation=OPERATION)
        return destination

    def read_git_file(self, dot: Path) -> Path | None:
        data = self.read_small(dot)
        if data is None:
            return None
        prefix = b"gitdir: "
        if not data.startswith(prefix):
            raise NotARepositoryError("the .git file is not valid", operation=OPERATION)
        value = os.fsdecode(_strip_line_end(data[len(prefix) :]))
        if not value:
            raise NotARepositoryError("the .git file is not valid", operation=OPERATION)
        if value.startswith(_UNCERTAIN_PREFIXES):
            self.refuse(ReferenceKind.GIT_DIR, dot, value)
            return None
        target = value if os.path.isabs(value) else os.path.join(self.top, value)
        return self.admit(ReferenceKind.GIT_DIR, dot, _real(target), target)

    def reject_subfolder(self) -> NoReturn:
        for parent in self.top.parents:
            if _lstat(parent / ".git") is not None or _looks_like_git_dir(parent):
                raise NotARepositoryError(
                    "folder is inside a repository; name the repository's top folder",
                    operation=OPERATION,
                )
        raise NotARepositoryError("folder is not a Git repository", operation=OPERATION)

    def reject_inner_git_dir(self) -> None:
        for parent in self.top.parents:
            if _looks_like_git_dir(parent):
                raise NotARepositoryError(
                    "folder is inside a Git folder; name the repository's top folder",
                    operation=OPERATION,
                )
        sibling = self.top.parent / ".git"
        if _lstat(sibling) is not None and _real(sibling) == self.top:
            raise NotARepositoryError(
                "folder is the Git folder of a repository; name the repository's top folder",
                operation=OPERATION,
            )

    def locate_common_dir(self, git_dir: Path) -> Path | None:
        source = git_dir / "commondir"
        if not os.path.lexists(source):
            return git_dir
        data = self.read_small(source)
        if data is None:
            return None
        value = os.fsdecode(_strip_line_end(data))
        if not value:
            raise NotARepositoryError("the commondir file is empty", operation=OPERATION)
        accepted = self.resolve(ReferenceKind.COMMON_DIR, source, value, [git_dir])
        if not accepted:
            return None
        common_dir = accepted[0][1]
        if not common_dir.is_dir():
            raise NotARepositoryError("the shared Git folder is missing", operation=OPERATION)
        return common_dir

    def walk(self, root: Path) -> None:
        stack = [root]
        while stack:
            folder = stack.pop()
            if folder in self.walked:
                continue
            self.walked.add(folder)
            try:
                with os.scandir(folder) as iterator:
                    entries = list(iterator)
            except OSError:
                self.refuse(ReferenceKind.UNREADABLE, folder, folder)
                continue
            for entry in entries:
                self.visit(Path(entry.path), stack)

    def visit(self, path: Path, stack: list[Path]) -> None:
        info = _lstat(path)
        if info is None:
            return
        mode = info.st_mode
        target = path
        if stat.S_ISLNK(mode):
            destination = self.admit(ReferenceKind.SYMLINK, path, _real(path), _readlink(path))
            if destination is None:
                return
            followed = _lstat(destination)
            if followed is None:
                return
            mode = followed.st_mode
            target = destination
        if stat.S_ISDIR(mode):
            stack.append(target)
        elif _is_special(mode):
            self.refuse(ReferenceKind.SPECIAL_FILE, path, target)

    def scan_objects(self, first: Path) -> None:
        queue = [first]
        while queue:
            folder = queue.pop(0)
            if folder in self.object_dirs:
                continue
            self.object_dirs.append(folder)
            self.walk(folder)
            info_dir = self.follow(folder / "info")
            if info_dir is None:
                continue
            source = info_dir / "alternates"
            if not os.path.lexists(source):
                continue
            data = self.read_small(source)
            if data is None:
                continue
            for line in data.split(b"\n"):
                if not line or line.startswith(b"#"):
                    continue
                text = os.fsdecode(line)
                if line.startswith(b'"'):
                    self.refuse(ReferenceKind.ALTERNATES, source, text)
                    continue
                for _, destination in self.resolve(
                    ReferenceKind.ALTERNATES, source, text, [folder]
                ):
                    if destination.is_dir():
                        queue.append(destination)

    def scan_configs(self, git_dir: Path, common_dir: Path) -> None:
        queue: list[tuple[Path, Path]] = []
        for seen in (common_dir / "config", git_dir / "config.worktree"):
            if not os.path.lexists(seen):
                continue
            real = self.follow(seen)
            if real is not None:
                queue.append((seen, real))
        while queue:
            seen, real = queue.pop(0)
            if real in self.config_seen:
                continue
            self.config_seen.add(real)
            entries = self.load_config(seen, real)
            for key, value in entries:
                for item in self.config_entry(key, value, seen, git_dir, common_dir):
                    queue.append(item)

    def load_config(self, seen: Path, real: Path) -> Sequence[tuple[str, bytes]]:
        try:
            info = os.stat(real)
        except FileNotFoundError:
            return ()
        except OSError:
            self.refuse(ReferenceKind.UNREADABLE, seen, real)
            return ()
        if not stat.S_ISREG(info.st_mode):
            self.refuse(ReferenceKind.SPECIAL_FILE, seen, real)
            return ()
        if info.st_size > self.cap:
            self.refuse(ReferenceKind.TOO_LARGE, seen, real)
            return ()
        try:
            entries = self.read_config(real)
        except Exception:
            self.refuse(ReferenceKind.UNREADABLE, seen, real)
            return ()
        self.config_files.append(real)
        return entries

    def config_entry(
        self, key: str, value: bytes, seen: Path, git_dir: Path, common_dir: Path
    ) -> list[tuple[Path, Path]]:
        section, variable = _setting_name(key)
        text = os.fsdecode(value)
        name = f"{section}.{variable}"
        if section in ("include", "includeif") and variable == "path":
            return self.resolve(ReferenceKind.INCLUDE, seen, text, [seen.parent])
        if name == "core.worktree":
            self.resolve(ReferenceKind.CORE_WORKTREE, seen, text, [git_dir, common_dir])
        elif name in _PATH_SETTINGS:
            self.resolve(_PATH_SETTINGS[name], seen, text, [git_dir, common_dir, self.top])
        elif name == "extensions.refstorage":
            self.check_ref_storage(seen, text, git_dir, common_dir)
        return []

    def check_ref_storage(self, seen: Path, text: str, git_dir: Path, common_dir: Path) -> None:
        if "://" not in text:
            return
        backend, payload = text.split("://", 1)
        if backend not in _REF_FORMATS:
            self.refuse(ReferenceKind.REF_STORAGE, seen, text)
            return
        if payload:
            self.resolve(ReferenceKind.REF_STORAGE, seen, payload, [git_dir, common_dir])
