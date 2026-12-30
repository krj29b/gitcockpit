"""Process coordinator and bounded file/stream readers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import signal
import subprocess
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

MAX_PREVIEW_BYTES = 256 * 1024
MAX_PREVIEW_LINES = 800
MAX_PREVIEW_LINE_CHARS = 4000
MAX_TASK_OUTPUT_BYTES = 512 * 1024
MAX_SEARCH_RESULTS = 200
MAX_SEARCH_BYTES = 512 * 1024
MAX_AI_DIFF_BYTES = 16 * 1024
_READ_CHUNK_SIZE = 16 * 1024


@dataclass(frozen=True, slots=True)
class FilePreview:
    """Bounded file preview result."""

    text: str
    is_binary: bool
    truncated: bool


@dataclass(frozen=True, slots=True)
class BoundedOutput:
    """Bounded byte stream capture result."""

    data: bytes
    truncated: bool


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of a coordinated subprocess run."""

    returncode: int | None
    output: str
    cancelled: bool
    truncated: bool
    error: str = ""


def truncate_preview_text(
    text: str,
    *,
    max_lines: int = MAX_PREVIEW_LINES,
    max_line_chars: int = MAX_PREVIEW_LINE_CHARS,
) -> tuple[str, bool]:
    """Bound preview text by line count and per-line character length."""
    lines = text.splitlines()
    was_truncated = False
    capped: list[str] = []
    for line in lines[:max_lines]:
        if len(line) > max_line_chars:
            capped.append(f"{line[:max_line_chars]} ... [line truncated]")
            was_truncated = True
        else:
            capped.append(line)
    result = "\n".join(capped)
    if len(lines) > max_lines:
        result += f"\n\n... [Truncated {len(lines) - max_lines} lines for performance]"
        was_truncated = True
    return result, was_truncated


def read_file_preview(
    path: Path,
    *,
    max_bytes: int = MAX_PREVIEW_BYTES,
    max_lines: int = MAX_PREVIEW_LINES,
) -> FilePreview:
    """Read a bounded preview from a file, skipping binary content."""
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if b"\x00" in raw[:8192]:
        return FilePreview(
            text=f"[Binary file preview skipped: {path.name}]",
            is_binary=True,
            truncated=False,
        )
    byte_truncated = len(raw) > max_bytes
    decoded = raw[:max_bytes].decode("utf-8", errors="replace")
    bounded, line_truncated = truncate_preview_text(decoded, max_lines=max_lines)
    if byte_truncated:
        bounded += f"\n\n... [Truncated at {max_bytes // 1024} KiB]"
    return FilePreview(
        text=bounded,
        is_binary=False,
        truncated=byte_truncated or line_truncated,
    )


def spawn_kwargs_for_process_group() -> dict[str, object]:
    """Return platform kwargs so a child subprocess owns its process group/session."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def _terminate_posix_group(proc: asyncio.subprocess.Process, grace_seconds: float) -> None:
    killpg = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if killpg is not None:
            killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
    try:
        async with asyncio.timeout(grace_seconds):
            await proc.wait()
        return
    except TimeoutError:
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if killpg is not None:
            killpg(proc.pid, sigkill)
        elif proc.returncode is None:
            proc.kill()
    await proc.wait()


async def _terminate_windows_tree(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(OSError):
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(proc.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            proc.kill()
    await proc.wait()


async def terminate_process_tree(
    proc: asyncio.subprocess.Process,
    *,
    grace_seconds: float = 2.0,
) -> None:
    """Terminate a child subprocess and its descendants and wait for exit."""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        await _terminate_windows_tree(proc)
    else:
        await _terminate_posix_group(proc, grace_seconds)


async def read_stream_bounded(
    stream: asyncio.StreamReader | None,
    max_bytes: int,
) -> BoundedOutput:
    """Keep only the prefix, but drain to EOF so a full pipe cannot block the child."""
    data = bytearray()
    truncated = False
    if stream is not None:
        while chunk := await stream.read(_READ_CHUNK_SIZE):
            remaining = max_bytes - len(data)
            data.extend(chunk[:remaining])
            truncated |= len(chunk) > remaining
    return BoundedOutput(bytes(data), truncated)


async def iter_bounded_lines(
    stream: asyncio.StreamReader | None, max_bytes: int
) -> AsyncIterator[bytes | None]:
    """Split chunks on LF without StreamReader's line limit. None marks overflow."""
    if stream is None:
        return
    pending = bytearray()
    remaining = max_bytes
    while chunk := await stream.read(_READ_CHUNK_SIZE):
        first, *parts = chunk[:remaining].split(b"\n")
        pending.extend(first)
        for part in parts:
            yield bytes(pending).removesuffix(b"\r")
            pending = bytearray(part)
        remaining -= len(chunk)
        if remaining < 0:
            break
    if pending:
        yield bytes(pending)
    if remaining < 0:
        yield None


async def stop_and_drain(proc: asyncio.subprocess.Process) -> None:
    """Reap a child after abandoning its readers, even if a pipe is paused."""
    await asyncio.gather(
        terminate_process_tree(proc),
        read_stream_bounded(proc.stdout, 0),
        read_stream_bounded(proc.stderr, 0),
    )


def split_command_line(raw: str, *, windows: bool | None = None) -> list[str]:
    """Split a command string into argv, preserving Windows backslashes."""
    is_win = (os.name == "nt") if windows is None else windows
    if not is_win:
        return shlex.split(raw, posix=True)
    tokens: list[str] = []
    for token in shlex.split(raw, posix=False):
        if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
            tokens.append(token[1:-1].replace('\\"', '"'))
        elif len(token) >= 2 and token[0] == "'" and token[-1] == "'":
            tokens.append(token[1:-1])
        else:
            tokens.append(token)
    return tokens


def check_runner_available(cmd: list[str]) -> str | None:
    """Return an error message if the command executable is missing, else None."""
    if not cmd or not cmd[0].strip():
        return "Empty command."
    exe = cmd[0]
    if Path(exe).is_file() or shutil.which(exe) is not None:
        return None
    return f"Runner '{exe}' not found on PATH."


async def _read_lines_bounded(
    stream: asyncio.StreamReader | None,
    max_bytes: int,
    on_line: Callable[[str], object] | None,
) -> tuple[str, bool]:
    lines: list[str] = []
    truncated = False
    async for raw_line in iter_bounded_lines(stream, max_bytes):
        if raw_line is None:
            truncated = True
            text = f"... [Output truncated at {max_bytes // 1024} KiB]"
        else:
            text = raw_line.decode("utf-8", errors="replace")
        lines.append(text)
        if on_line is not None:
            on_line(text)
    return "\n".join(lines), truncated


class ProcessCoordinator:
    """Owns the active task/check subprocess, cancellation, and cleanup."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._run_lock = asyncio.Lock()
        self._cancel_requested = False

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def cancel(self) -> bool:
        """Terminate the active process tree and wait until it exits."""
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return False
        self._cancel_requested = True
        await terminate_process_tree(proc)
        return True

    async def shutdown(self) -> None:
        """Terminate any active child process during application shutdown."""
        await self.cancel()

    async def run(
        self,
        cmd: list[str],
        cwd: str | Path,
        *,
        on_line: Callable[[str], object] | None = None,
        max_bytes: int = MAX_TASK_OUTPUT_BYTES,
    ) -> RunResult:
        """Run a command exclusively, cancelling any prior active child first."""
        await self.cancel()
        async with self._run_lock:
            missing = check_runner_available(cmd)
            if missing is not None:
                return RunResult(
                    returncode=None,
                    output="",
                    cancelled=False,
                    truncated=False,
                    error=missing,
                )
            return await self._spawn_and_wait(cmd, cwd, on_line=on_line, max_bytes=max_bytes)

    async def _spawn_and_wait(
        self,
        cmd: list[str],
        cwd: str | Path,
        *,
        on_line: Callable[[str], object] | None,
        max_bytes: int,
    ) -> RunResult:
        self._cancel_requested = False
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **spawn_kwargs_for_process_group(),  # type: ignore[arg-type]
            )
        except OSError as exc:
            return RunResult(
                returncode=None,
                output="",
                cancelled=False,
                truncated=False,
                error=str(exc),
            )
        self._proc = proc
        truncated = False
        output = ""
        try:
            output, truncated = await _read_lines_bounded(proc.stdout, max_bytes, on_line)
            if truncated:
                await stop_and_drain(proc)
            else:
                await proc.wait()
            return RunResult(
                returncode=proc.returncode,
                output=output,
                cancelled=self._cancel_requested,
                truncated=truncated,
            )
        finally:
            if proc.returncode is None:
                await stop_and_drain(proc)
            if self._proc is proc:
                self._proc = None
