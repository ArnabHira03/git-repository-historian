from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from git_repository_historian.models import LimitKind, LimitRecord
from git_repository_historian.reader.errors import (
    BusyError,
    GitFailureError,
    LimitReachedError,
    OperationCancelledError,
)
from git_repository_historian.reader.limits import Limits

IS_LINUX = sys.platform.startswith("linux")
if IS_LINUX:
    import resource

WRITE_CHUNK = 64 * 1024


class CancelToken:
    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


class Deadline:
    __slots__ = ("_clock", "_end", "seconds")

    def __init__(self, seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.seconds = seconds
        self._clock = clock
        self._end = clock() + seconds

    @property
    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())

    @property
    def passed(self) -> bool:
        return self.remaining <= 0


class InputFilter(Protocol):
    def feed(self, chunk: bytes) -> bytes: ...

    def finish(self) -> None: ...


class SlotPool:
    def __init__(self, total: int) -> None:
        self._total = total
        self._free = total
        self._condition = threading.Condition()

    @property
    def total(self) -> int:
        return self._total

    @property
    def free(self) -> int:
        with self._condition:
            return self._free

    def acquire(
        self,
        count: int,
        *,
        wait_seconds: float,
        poll_seconds: float,
        cancel: CancelToken | None,
        operation: str,
    ) -> None:
        if count > self._total:
            raise _busy(self._total, operation)
        end = time.monotonic() + wait_seconds
        with self._condition:
            while self._free < count:
                if cancel is not None and cancel.cancelled:
                    raise OperationCancelledError("operation cancelled", operation=operation)
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise _busy(self._total, operation)
                self._condition.wait(min(poll_seconds, remaining))
            self._free -= count

    def release(self, count: int) -> None:
        with self._condition:
            self._free = min(self._total, self._free + count)
            self._condition.notify_all()


def _busy(total: int, operation: str) -> BusyError:
    return BusyError(
        "reader is busy: every Git process slot is in use",
        LimitRecord(LimitKind.PROCESS_SLOTS, total, operation),
        operation=operation,
    )


@dataclass(frozen=True, slots=True)
class ProcessSpec:
    argv: tuple[str | bytes, ...]
    env: dict[str, str]
    cwd: str | bytes


def _set_memory_limit(pid: int, limit: int) -> None:
    if not IS_LINUX or limit <= 0:
        return
    with contextlib.suppress(OSError, ValueError):
        resource.prlimit(pid, resource.RLIMIT_DATA, (limit, limit))


def _has_exited(proc: subprocess.Popen[bytes]) -> bool:
    if proc.returncode is not None:
        return True
    try:
        result = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
    except ChildProcessError:
        return True
    return result is not None


def _signal_group(proc: subprocess.Popen[bytes], signum: int) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signum)


@dataclass
class _Child:
    proc: subprocess.Popen[bytes]
    stderr: bytearray = field(default_factory=bytearray)
    stderr_open: bool = True


class Execution:
    def __init__(
        self,
        specs: Sequence[ProcessSpec],
        *,
        operation: str,
        limits: Limits,
        timeout: float,
        time_kind: LimitKind,
        max_output: int | None,
        cancel: CancelToken | None,
        stdin: Iterable[bytes] | None,
        input_filter: InputFilter | None,
        slots: SlotPool | None,
    ) -> None:
        self._specs = tuple(specs)
        self._operation = operation
        self._limits = limits
        self._timeout = timeout
        self._remaining = timeout
        self._time_kind = time_kind
        self._max_output = max_output
        self._cancel = cancel
        self._stdin_source = stdin
        self._stdin_iter: Iterator[bytes] | None = None
        self._input_filter = input_filter
        self._slots = slots
        self._slot_count = len(self._specs)
        self._holding_slots = False
        self._children: list[_Child] = []
        self._selector: selectors.BaseSelector | None = None
        self._stdin_fd: int | None = None
        self._stdout_fd: int | None = None
        self._pending = b""
        self._output_total = 0
        self._finished = False
        self._closed = False
        self.returncodes: tuple[int, ...] = ()

    @property
    def pids(self) -> tuple[int, ...]:
        return tuple(child.proc.pid for child in self._children)

    @property
    def finished(self) -> bool:
        return self._finished

    def stderr(self, index: int = -1) -> bytes:
        if not self._children:
            return b""
        return bytes(self._children[index].stderr)

    def start(self) -> None:
        if self._slots is not None:
            self._slots.acquire(
                self._slot_count,
                wait_seconds=self._limits.busy_wait_seconds,
                poll_seconds=self._limits.poll_seconds,
                cancel=self._cancel,
                operation=self._operation,
            )
            self._holding_slots = True
        try:
            self._check_cancel()
            self._spawn()
        except BaseException:
            self.close()
            raise

    def _spawn(self) -> None:
        selector = selectors.DefaultSelector()
        self._selector = selector
        previous_stdout: int | None = None
        for index, spec in enumerate(self._specs):
            stdin_arg: int
            if index == 0:
                stdin_arg = (
                    subprocess.PIPE if self._stdin_source is not None else subprocess.DEVNULL
                )
            else:
                assert previous_stdout is not None
                stdin_arg = previous_stdout
            try:
                proc = subprocess.Popen(
                    list(spec.argv),
                    stdin=stdin_arg,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=spec.env,
                    cwd=spec.cwd,
                    start_new_session=True,
                    close_fds=True,
                    bufsize=0,
                )
            except OSError as error:
                raise GitFailureError(
                    "Git could not be started", operation=self._operation
                ) from error
            self._children.append(_Child(proc))
            _set_memory_limit(proc.pid, self._limits.git_memory_bytes)
            if index > 0:
                prior = self._children[index - 1].proc
                if prior.stdout is not None:
                    prior.stdout.close()
            assert proc.stdout is not None and proc.stderr is not None
            previous_stdout = proc.stdout.fileno()
            os.set_blocking(proc.stderr.fileno(), False)
            selector.register(proc.stderr.fileno(), selectors.EVENT_READ, ("err", index))
        last = self._children[-1].proc
        assert last.stdout is not None
        self._stdout_fd = last.stdout.fileno()
        os.set_blocking(self._stdout_fd, False)
        selector.register(self._stdout_fd, selectors.EVENT_READ, ("out", 0))
        first = self._children[0].proc
        if self._stdin_source is not None:
            assert first.stdin is not None
            self._stdin_iter = iter(self._stdin_source)
            self._stdin_fd = first.stdin.fileno()
            os.set_blocking(self._stdin_fd, False)
            selector.register(self._stdin_fd, selectors.EVENT_WRITE, ("in", 0))

    def _check_cancel(self) -> None:
        if self._cancel is not None and self._cancel.cancelled:
            raise OperationCancelledError("operation cancelled", operation=self._operation)

    def _limit_error(self, kind: LimitKind, value: int | float, message: str) -> LimitReachedError:
        return LimitReachedError(
            message, LimitRecord(kind, value, self._operation), operation=self._operation
        )

    def _spend(self, seconds: float) -> None:
        self._remaining -= seconds

    def _check_time(self) -> float:
        self._check_cancel()
        if self._remaining <= 0:
            raise self._limit_error(self._time_kind, self._timeout, "Git took too long")
        return self._remaining

    def read_chunk(self) -> bytes | None:
        if self._closed or self._finished:
            return None
        while True:
            if self._stdout_fd is None and not any(c.stderr_open for c in self._children):
                self._wait_for_exit()
                return None
            data = self._poll_once()
            if data:
                return data

    def _poll_once(self) -> bytes | None:
        remaining = self._check_time()
        assert self._selector is not None
        wait = min(self._limits.poll_seconds, remaining)
        started = time.monotonic()
        events = self._selector.select(wait)
        self._spend(time.monotonic() - started)
        output: bytes | None = None
        for key, _mask in events:
            role, index = key.data
            if role == "in":
                self._write_stdin()
            elif role == "err":
                self._read_stderr(index)
            else:
                output = self._read_stdout()
        return output

    def _close_stdin(self) -> None:
        if self._stdin_fd is None:
            return
        assert self._selector is not None
        with contextlib.suppress(KeyError, ValueError):
            self._selector.unregister(self._stdin_fd)
        first = self._children[0].proc
        if first.stdin is not None:
            with contextlib.suppress(OSError):
                first.stdin.close()
        self._stdin_fd = None
        self._pending = b""

    def _next_input(self) -> bool:
        assert self._stdin_iter is not None
        while not self._pending:
            try:
                chunk = next(self._stdin_iter)
            except StopIteration:
                if self._input_filter is not None:
                    self._input_filter.finish()
                return False
            if not isinstance(chunk, bytes):
                raise TypeError("Git input must be bytes")
            if self._input_filter is not None:
                chunk = self._input_filter.feed(chunk)
            self._pending = chunk
        return True

    def _write_stdin(self) -> None:
        if self._stdin_fd is None:
            return
        if not self._pending and not self._next_input():
            self._close_stdin()
            return
        try:
            written = os.write(self._stdin_fd, self._pending[:WRITE_CHUNK])
        except BlockingIOError:
            return
        except (BrokenPipeError, ConnectionResetError):
            self._close_stdin()
            return
        self._pending = self._pending[written:]

    def _read_stderr(self, index: int) -> None:
        child = self._children[index]
        stream = child.proc.stderr
        assert stream is not None and self._selector is not None
        try:
            data = os.read(stream.fileno(), self._limits.read_chunk_bytes)
        except BlockingIOError:
            return
        if not data:
            self._selector.unregister(stream.fileno())
            child.stderr_open = False
            return
        room = self._limits.error_output_bytes - len(child.stderr)
        if room > 0:
            child.stderr += data[:room]

    def _read_stdout(self) -> bytes | None:
        assert self._stdout_fd is not None and self._selector is not None
        try:
            data = os.read(self._stdout_fd, self._limits.read_chunk_bytes)
        except BlockingIOError:
            return None
        if not data:
            self._selector.unregister(self._stdout_fd)
            self._stdout_fd = None
            return None
        self._output_total += len(data)
        if self._max_output is not None and self._output_total > self._max_output:
            raise self._limit_error(
                LimitKind.COMMAND_OUTPUT, self._max_output, "Git output is too large"
            )
        return data

    def _wait_for_exit(self) -> None:
        self._close_stdin()
        delay = 0.001
        while not all(_has_exited(child.proc) for child in self._children):
            remaining = self._check_time()
            pause = min(delay, self._limits.poll_seconds, remaining)
            started = time.monotonic()
            time.sleep(pause)
            self._spend(time.monotonic() - started)
            delay = min(delay * 2, self._limits.poll_seconds)
        self._finished = True
        self._shutdown()

    def _shutdown(self) -> None:
        running = [c.proc for c in self._children if not _has_exited(c.proc)]
        for proc in running:
            _signal_group(proc, signal.SIGTERM)
        if running:
            end = time.monotonic() + self._limits.terminate_grace_seconds
            while time.monotonic() < end and not all(_has_exited(p) for p in running):
                time.sleep(0.01)
        for child in self._children:
            _signal_group(child.proc, signal.SIGKILL)
        codes = []
        for child in self._children:
            proc = child.proc
            if proc.returncode is None:
                with contextlib.suppress(ChildProcessError):
                    proc.wait()
            codes.append(proc.returncode if proc.returncode is not None else -signal.SIGKILL)
        self.returncodes = tuple(codes)
        self._release()

    def _release(self) -> None:
        if self._selector is not None:
            self._selector.close()
            self._selector = None
        self._stdin_fd = None
        self._stdout_fd = None
        for child in self._children:
            for stream in (child.proc.stdin, child.proc.stdout, child.proc.stderr):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
            child.stderr_open = False
        if self._holding_slots and self._slots is not None:
            self._holding_slots = False
            self._slots.release(self._slot_count)
        self._closed = True

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._shutdown()
        finally:
            self._release()

    def drain(self, sink: Callable[[bytes], None]) -> None:
        while True:
            chunk = self.read_chunk()
            if chunk is None:
                return
            sink(chunk)
