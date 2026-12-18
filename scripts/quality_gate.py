#!/usr/bin/env python3
"""Strict quality gate runner for gitcockpit.

Every step must exit 0. Static analysis and hygiene gates run concurrently with buffered
output (so diagnostics never interleave), followed by the pytest suite with coverage.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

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
        proc = subprocess.run(cmd, cwd=ROOT, check=False, capture_output=True, text=True)
        return GateResult(name, proc.returncode, proc.stdout, proc.stderr, time.monotonic() - t0)

    return GateStep(name=name, run=run)


def _radon_gate() -> GateResult:
    """Fail when any function, method, or class is graded C or worse by radon."""
    name = "Radon Cyclomatic Complexity Gate (Grade A/B only)"
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "radon", "cc", *TARGETS, "-j"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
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

    git_ls = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=False, capture_output=True, text=True
    )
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
    for module in ("git.py", "issues.py", "tasks.py", "runner.py"):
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
    "-m",
    "pytest",
    "--cov=gitcockpit",
    "--cov-report=term-missing",
)


def _emit_result(result: GateResult) -> None:
    print(f"\n=== [GATE] {result.name} ({result.elapsed_s:.2f}s) ===", flush=True)
    if result.stdout:
        print(result.stdout, end="", flush=True)
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr, flush=True)


def _run_static_gates() -> int:
    with ThreadPoolExecutor(max_workers=len(STATIC_STEPS)) as pool:
        futures = [pool.submit(step.run) for step in STATIC_STEPS]
        results = [future.result() for future in futures]

    failed = [r for r in results if r.returncode != 0]
    for result in results:
        _emit_result(result)
    if failed:
        names = ", ".join(r.name for r in failed)
        print(f"\n[FAILED] Quality Gate failed: {names}", file=sys.stderr)
        return failed[0].returncode
    return 0


def main() -> int:
    t0 = time.monotonic()
    static_rc = _run_static_gates()
    if static_rc != 0:
        return static_rc

    print("\n=== [GATE] Pytest + Coverage (fail_under in pyproject) ===", flush=True)
    pytest_rc = subprocess.run(list(PYTEST_CMD), cwd=ROOT, check=False).returncode
    if pytest_rc != 0:
        print("\n[FAILED] Quality Gate failed: Pytest + Coverage", file=sys.stderr)
        return pytest_rc

    print(
        f"\n=== [PASSED] All gitcockpit quality gates succeeded in {time.monotonic() - t0:.2f}s. ==="
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
