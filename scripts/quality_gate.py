#!/usr/bin/env python3
"""Strict quality gate runner for gitcockpit.

Every step must exit 0. Static analysis and hygiene gates run concurrently with buffered
output (so diagnostics never interleave), followed by the pytest suite with coverage.
"""

from __future__ import annotations

import json
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_INTERRUPTED = Event()
ROOT = Path(__file__).resolve().parents[1]
TARGETS = ["src", "tests", "scripts"]
RADON_ALLOWED_RANKS = frozenset({"A", "B"})
FORBIDDEN_TRACKED_RE = re.compile(
    r"(?i)(?:^|/)(?:"
    r"\.env(?:\..*)?$"
    r"|.*\.key$"
    r"|.*\.pem$"
    r"|.*\.bak(?:\..*)?$"
    r"|local_issues\.json$"
    r")"
)


@dataclass(frozen=True, slots=True)
class GateResult:
    name: str
    returncode: int
    stdout: str
    stderr: str
    elapsed_s: float


@dataclass(frozen=True, slots=True)
class GateStep:
    name: str
    run: Callable[[], GateResult]


def _command(name: str, cmd: list[str]) -> GateStep:
    def run() -> GateResult:
        t0 = time.monotonic()
        proc = _capture(cmd)
        return GateResult(name, proc.returncode, proc.stdout, proc.stderr, time.monotonic() - t0)

    return GateStep(name=name, run=run)


def _radon_gate() -> GateResult:
    """Fail when any function, method, or class is graded C or worse by radon."""
    name = "Radon Cyclomatic Complexity Gate (Grade A/B only)"
    t0 = time.monotonic()
    proc = _capture([sys.executable, "-m", "radon", "cc", *TARGETS, "-j"])
    if proc.returncode != 0:
        return GateResult(name, proc.returncode, proc.stdout, proc.stderr, time.monotonic() - t0)

    report: dict[str, list[dict[str, object]] | dict[str, str]] = json.loads(proc.stdout)
    offenders: list[str] = []
    for path, blocks in report.items():
        if isinstance(blocks, dict):
            offenders.append(f"{path}: radon error: {blocks.get('error')}")
            continue
        offenders.extend(
            f"{path}:{block['lineno']} {block['name']} rank {block['rank']} "
            f"(complexity {block['complexity']})"
            for block in blocks
            if block["rank"] not in RADON_ALLOWED_RANKS
        )
    block_count = sum(len(b) for b in report.values() if isinstance(b, list))
    lines = [*offenders, f"{block_count} blocks analysed, {len(offenders)} graded C or worse."]
    return GateResult(
        name, 1 if offenders else 0, "\n".join(lines) + "\n", "", time.monotonic() - t0
    )


def _hygiene_gate() -> GateResult:
    """Fail when secrets/backups/local data are tracked or the layout invariants break."""
    name = "Repo Hygiene Gate"
    t0 = time.monotonic()
    errors: list[str] = []

    git_ls = _capture(["git", "ls-files"])
    if git_ls.returncode != 0:
        err_msg = git_ls.stderr.strip() or f"exit {git_ls.returncode}"
        errors.append(f"Failed to enumerate tracked files via git ls-files: {err_msg}")
    else:
        errors.extend(
            f"Sensitive/local file tracked in git: {tracked}"
            for tracked in git_ls.stdout.splitlines()
            if FORBIDDEN_TRACKED_RE.search(tracked.replace("\\", "/"))
        )

    pkg = ROOT / "src" / "gitcockpit"
    for module in ("git.py", "issues.py", "tasks.py", "runner.py", "workspace.py", "dist.py"):
        text = (pkg / module).read_text(encoding="utf-8")
        if re.search(r"^\s*(?:from|import)\s+(?:textual|rich)\b", text, re.MULTILINE):
            errors.append(f"{module} must not import Textual/Rich (see AGENTS.md conventions)")

    for required in ("LICENSE", "README.md", "AGENTS.md", "DEAD_ENDS.md"):
        if not (ROOT / required).is_file():
            errors.append(f"Missing required file: {required}")

    if errors:
        return GateResult(name, 1, "\n".join(errors) + "\n", "", time.monotonic() - t0)
    return GateResult(
        name, 0, "PASS: hygiene and layering invariants hold.\n", "", time.monotonic() - t0
    )


STATIC_STEPS: tuple[GateStep, ...] = (
    _command("Ruff Format Check", ["uv", "run", "ruff", "format", "--check", *TARGETS]),
    _command("Ruff Lint & McCabe Complexity (<=10)", ["uv", "run", "ruff", "check", *TARGETS]),
    _command("Pyright Type Check", [sys.executable, "-m", "pyright"]),
    GateStep("Radon Cyclomatic Complexity Gate (Grade A/B only)", _radon_gate),
    _command("Unref Dead Code Check", ["uv", "run", "unref", *TARGETS]),
    GateStep("Repo Hygiene Gate", _hygiene_gate),
)

PYTEST_CMD: tuple[str, ...] = (
    sys.executable,
    "-u",
    "-m",
    "pytest",
    "-n",
    "2",
    "-vv",
    "--durations=15",
    "-o",
    "faulthandler_timeout=30",
    "--cov=gitcockpit",
    "--cov-report=term-missing",
)


def _emit_result(result: GateResult) -> None:
    print(f"\n=== [GATE] {result.name} ({result.elapsed_s:.2f}s) ===", flush=True)
    if result.stdout:
        print(result.stdout, end="", flush=True)
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr, flush=True)


def _windows_job(pid: int) -> Callable[[], None] | None:
    """Own descendants even when taskkill cannot enumerate child processes."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes.wintypes import HANDLE

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = HANDLE
    kernel.OpenProcess.restype = HANDLE
    job = HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        return None
    # AssignProcessToJobObject requires PROCESS_SET_QUOTA and PROCESS_TERMINATE.
    process = HANDLE(kernel.OpenProcess(0x0101, False, pid))
    try:
        if not process or not kernel.AssignProcessToJobObject(job, process):
            kernel.CloseHandle(job)
            return None
    finally:
        if process:
            kernel.CloseHandle(process)

    def close() -> None:
        kernel.TerminateJobObject(job, 1)
        kernel.CloseHandle(job)

    return close


@contextmanager
def _spawn(
    cmd: list[str], *, capture: bool, env: dict[str, str] | None = None
) -> Iterator[subprocess.Popen[str]]:
    stream = subprocess.PIPE if capture else None
    proc = subprocess.Popen(
        cmd,
        cwd=ROOT,
        env=env,
        text=True,
        errors="replace",
        stdout=stream,
        stderr=stream,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )

    close_job = _windows_job(proc.pid)
    try:
        yield proc
    finally:
        if close_job:
            close_job()
        if proc.poll() is None:
            _stop(proc)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def _kill_posix(pid: int) -> None:
    # Task runner children can start independent sessions.
    descendants = {pid}
    with suppress(OSError, subprocess.TimeoutExpired):
        rows = subprocess.run(
            ["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, timeout=1, check=False
        ).stdout
        pairs = [tuple(map(int, line.split())) for line in rows.splitlines()]
        while more := {child for child, parent in pairs if parent in descendants} - descendants:
            descendants.update(more)
    with suppress(ProcessLookupError, PermissionError):
        kill_group = getattr(os, "killpg", None)
        if kill_group is not None:
            kill_group(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    for child in descendants - {pid}:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(child, getattr(signal, "SIGKILL", signal.SIGTERM))


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                check=False,
                timeout=3,
                capture_output=True,
            )
    else:
        _kill_posix(proc.pid)
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=2)


def _capture(cmd: list[str], seconds: float = 120) -> subprocess.CompletedProcess[str]:
    end = time.monotonic() + seconds
    with _spawn(cmd, capture=True) as proc:
        while not _INTERRUPTED.is_set():
            remaining = end - time.monotonic()
            if remaining <= 0:
                _stop(proc)
                return subprocess.CompletedProcess(
                    cmd, 124, "", f"{cmd[0]} timed out after {seconds}s"
                )
            try:
                stdout, stderr = proc.communicate(timeout=min(remaining, 0.5))
            except subprocess.TimeoutExpired:
                continue
            return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        _stop(proc)
        return subprocess.CompletedProcess(cmd, 130, "", "Interrupted")


def _checked(step: GateStep) -> GateResult:
    start = time.monotonic()
    try:
        return step.run()
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        return GateResult(step.name, 1, "", str(exc), time.monotonic() - start)


def _run_static_gates() -> list[GateResult]:
    _INTERRUPTED.clear()
    with ThreadPoolExecutor(max_workers=len(STATIC_STEPS)) as pool:
        futures = []
        for step in STATIC_STEPS:
            print(f"[START] {step.name}", flush=True)
            futures.append(pool.submit(_checked, step))
        try:
            for future in as_completed(futures):
                _emit_result(future.result())
        except KeyboardInterrupt:
            _INTERRUPTED.set()
            raise
        return [f.result() for f in futures]


@dataclass
class Progress:
    path: Path
    offsets: dict[Path, int] = field(default_factory=dict)
    # Each worker writes its own file and runs one test at a time: (start, node, phase).
    active: dict[Path, tuple[float, str, str]] = field(default_factory=dict)
    down: set[Path] = field(default_factory=set)
    current: str = "collection"
    count: int = 0
    durations: dict[str, float] = field(default_factory=dict)

    @property
    def started(self) -> float | None:
        return min((stamp for stamp, _, _ in self.active.values()), default=None)

    def stalled(self, now: float, limit: float) -> str | None:
        for stamp, node, phase in self.active.values():
            if now - stamp >= limit:
                return f"{node} [{phase}]"
        return None

    def _sources(self) -> list[Path]:
        pattern = f"{self.path.stem}.*{self.path.suffix}"
        candidates = [self.path, *sorted(self.path.parent.glob(pattern))]
        return [p for p in candidates if p.is_file() and p.suffix == self.path.suffix]

    def _apply_event(self, source: Path, stamp: float, node: str, phase: str) -> None:
        if phase == "down":  # written by the xdist controller; node is the worker id
            self.down.add(self.path.with_name(f"{self.path.stem}.{node}{self.path.suffix}"))
            return
        self.current = f"{node} [{phase}]"
        if phase == "start":
            self.active[source] = (stamp, node, phase)
            self.count += 1
        elif phase == "done":
            entry = self.active.pop(source, None)
            if entry is not None:
                module = node.split("::")[0]
                self.durations[module] = self.durations.get(module, 0.0) + stamp - entry[0]
        else:
            prev_stamp = self.active[source][0] if source in self.active else stamp
            self.active[source] = (prev_stamp, node, phase)

    def _read_file(self, path: Path) -> None:
        offset = self.offsets.get(path, 0)
        with path.open("rb") as handle:
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break
                stamp, node, phase = json.loads(raw)
                offset += len(raw)
                self._apply_event(path, stamp, node, phase)
        self.offsets[path] = offset

    def update(self) -> None:
        for source in self._sources():
            self._read_file(source)
        # A dead worker never writes "done"; its last events may be read after its "down".
        for source in self.down:
            self.active.pop(source, None)


def _watch(
    proc: subprocess.Popen[str], progress: Progress, test_limit: float, stage_limit: float
) -> int:
    end = time.monotonic() + stage_limit
    while proc.poll() is None:
        progress.update()
        now = time.monotonic()
        stalled = progress.stalled(now, test_limit)
        if stalled is not None:
            progress.current = stalled
            print(f"\n[TIMEOUT] pytest {stalled}", file=sys.stderr, flush=True)
            return 124
        if now >= end:
            print(f"\n[TIMEOUT] pytest {progress.current}", file=sys.stderr, flush=True)
            return 124
        time.sleep(0.1)
    progress.update()
    return proc.returncode


def _pytest(
    folder: Path,
    cmd: tuple[str, ...] = PYTEST_CMD,
    *,
    test_limit: float = 45,
    stage_limit: float = 900,
) -> GateResult:
    start = time.monotonic()
    progress = Progress(folder / "progress.jsonl")
    progress.path.touch()
    env = dict(
        os.environ,
        GITCOCKPIT_TEST_PROGRESS=str(progress.path),
        COVERAGE_FILE=str(folder / ".coverage"),
    )
    args = [*cmd, f"--junitxml={folder / 'junit.xml'}", "-o", f"cache_dir={folder / 'cache'}"]
    print(f"[START] pytest + coverage ({folder})", flush=True)
    with _spawn(args, capture=False, env=env) as proc:
        try:
            rc = _watch(proc, progress, test_limit, stage_limit)
        finally:
            _stop(proc)
    detail = f"{progress.count} tests started, last phase {progress.current}"
    detail += "".join(
        f"\n{module} {duration:.2f}s" for module, duration in sorted(progress.durations.items())
    )
    return GateResult("pytest", rc, detail + "\n", "", time.monotonic() - start)


def _summary(folder: Path, results: list[GateResult], elapsed: float, rc: int) -> None:
    lines = [f"{platform.system()} Python {platform.python_version()}"]
    if results:
        lines.append(
            f"Static wall time {elapsed - sum(r.elapsed_s for r in results if r.name == 'pytest'):.2f}s"
        )
    lines.extend(f"{r.name} {r.elapsed_s:.2f}s exit {r.returncode}" for r in results)
    if not results or results[-1].name != "pytest":
        lines.append("pytest skipped or interrupted")
    else:
        lines.append(results[-1].stdout)
    lines.append(f"[{'FAILED' if rc else 'PASSED'}] Total {elapsed:.2f}s")
    summary = "\n".join(lines) + "\n"
    (folder / "summary.txt").write_text(summary, encoding="utf-8")
    print(summary, flush=True)


def main() -> int:
    start = time.monotonic()
    base = ROOT / "build" / "quality"
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=base))
    results: list[GateResult] = []
    rc = 1
    try:
        results = _run_static_gates()
        rc = next((r.returncode for r in results if r.returncode), 0)
        if not rc:
            rc = 1
            result = _pytest(folder)
            results.append(result)
            rc = result.returncode
    except KeyboardInterrupt:
        rc = 130
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
    finally:
        _summary(folder, results, time.monotonic() - start, rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
