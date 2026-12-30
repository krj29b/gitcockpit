"""Task detection, pre-commit check detection, and optional AI commit drafting."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path

from .runner import (
    check_runner_available,
    read_stream_bounded,
    spawn_kwargs_for_process_group,
    split_command_line,
    stop_and_drain,
)

MAX_AI_DIFF_CHARS = 8000
MAX_MANIFEST_BYTES = 256 * 1024
MAX_AI_RESPONSE_BYTES = 64 * 1024
_MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?!=)")


def _read_text_bounded(path: Path, max_bytes: int = MAX_MANIFEST_BYTES) -> str:
    with path.open("rb") as handle:
        raw = handle.read(max_bytes)
    return raw.decode("utf-8", errors="replace")


def _makefile_tasks(root: Path) -> list[dict[str, object]]:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return []
    tasks: list[dict[str, object]] = []
    for line in _read_text_bounded(makefile).splitlines():
        match = _MAKE_TARGET_RE.match(line)
        if match and not match.group(1).startswith("."):
            name = match.group(1)
            tasks.append({"source": "Makefile", "name": name, "cmd": ["make", name]})
    return tasks


def _justfile_tasks(root: Path) -> list[dict[str, object]]:
    justfile = root / "justfile"
    if not justfile.is_file():
        return []
    tasks: list[dict[str, object]] = []
    for line in _read_text_bounded(justfile).splitlines():
        match = _MAKE_TARGET_RE.match(line)
        if match and not match.group(1).startswith("_"):
            name = match.group(1)
            tasks.append({"source": "justfile", "name": name, "cmd": ["just", name]})
    return tasks


def _package_json_tasks(root: Path) -> list[dict[str, object]]:
    pkg = root / "package.json"
    if not pkg.is_file():
        return []
    data = json.loads(_read_text_bounded(pkg))
    if not isinstance(data, dict):
        raise ValueError("package.json root must be a JSON object")
    scripts = data.get("scripts")
    if scripts is None:
        return []
    if not isinstance(scripts, dict):
        raise ValueError("package.json 'scripts' must be a JSON object")
    return [
        {"source": "package.json", "name": name, "cmd": ["npm", "run", name]}
        for name in scripts
        if isinstance(name, str) and name.strip()
    ]


def _pyproject_script_tasks(data: dict[str, object]) -> list[dict[str, object]]:
    project = data.get("project")
    if not isinstance(project, dict):
        return []
    scripts = project.get("scripts")
    if not isinstance(scripts, dict):
        return []
    return [
        {"source": "pyproject.toml", "name": name, "cmd": [name]}
        for name in scripts
        if isinstance(name, str) and name.strip()
    ]


def _pyproject_tasks(root: Path) -> list[dict[str, object]]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    data = tomllib.loads(_read_text_bounded(pyproject))
    if not isinstance(data, dict):
        raise ValueError("pyproject.toml root must be a table")
    tasks = _pyproject_script_tasks(data)
    tool = data.get("tool")
    tool_dict = tool if isinstance(tool, dict) else {}
    if "pytest" in tool_dict or (root / "tests").is_dir():
        tasks.append({"source": "pyproject.toml", "name": "pytest", "cmd": ["pytest", "-q"]})
    if "ruff" in tool_dict:
        tasks.append(
            {"source": "pyproject.toml", "name": "ruff check", "cmd": ["ruff", "check", "."]}
        )
    return tasks


def detect_tasks_with_errors(
    repo_path: str | Path,
) -> tuple[list[dict[str, object]], list[str]]:
    """Detect runnable project tasks, isolating parse/read errors per manifest source."""
    root = Path(repo_path)
    sources: tuple[tuple[str, Callable[[Path], list[dict[str, object]]]], ...] = (
        ("Makefile", _makefile_tasks),
        ("justfile", _justfile_tasks),
        ("package.json", _package_json_tasks),
        ("pyproject.toml", _pyproject_tasks),
    )
    tasks: list[dict[str, object]] = []
    warnings: list[str] = []
    for label, loader in sources:
        try:
            tasks.extend(loader(root))
        except Exception as exc:
            warnings.append(f"{label}: {exc}")
    return tasks, warnings


def detect_tasks(repo_path: str | Path) -> list[dict[str, object]]:
    """Detect runnable project tasks from Makefile, justfile, package.json, and pyproject.toml."""
    tasks, _ = detect_tasks_with_errors(repo_path)
    return tasks


def detect_check_command(repo_path: str | Path) -> list[str] | None:
    """Detect a pre-commit check command (pre-commit, ruff, or pytest)."""
    root = Path(repo_path)
    if (root / ".pre-commit-config.yaml").is_file() and shutil.which("pre-commit"):
        return ["pre-commit", "run"]
    if shutil.which("ruff") and (
        (root / "pyproject.toml").is_file() or (root / "ruff.toml").is_file()
    ):
        return ["ruff", "check", "."]
    if shutil.which("pytest") and (
        (root / "tests").is_dir() or (root / "pyproject.toml").is_file()
    ):
        return ["pytest", "-q"]
    return None


def format_command(cmd: list[str]) -> str:
    """Format a command list cleanly for user disclosure and confirmation prompts."""
    if os.name == "nt":
        return subprocess.list2cmdline(cmd)
    return shlex.join(cmd)


def resolve_llm_command() -> list[str] | None:
    """Resolve optional LLM command from GIT_BROWSER_LLM_CMD or local ollama."""
    configured = os.environ.get("GIT_BROWSER_LLM_CMD", "").strip()
    if configured:
        return split_command_line(configured)
    if shutil.which("ollama"):
        return ["ollama", "run", "llama3.2"]
    return None


async def draft_commit_message(diff: str, cmd: list[str], cwd: str) -> tuple[bool, str]:
    """Pipe a truncated staged diff to an LLM CLI command to draft a commit message."""
    if not diff.strip():
        return False, "No staged diff to summarize."
    missing = check_runner_available(cmd)
    if missing is not None:
        return False, missing
    prompt = (
        "Write a concise git commit message (subject line + optional short bullets) "
        "for the following staged diff:\n\n"
        f"{diff[:MAX_AI_DIFF_CHARS]}"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **spawn_kwargs_for_process_group(),  # type: ignore[arg-type]
        )
    except Exception as exc:
        return False, str(exc)

    try:
        if proc.stdin is not None:
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
        out_res, err_res = await asyncio.gather(
            read_stream_bounded(proc.stdout, MAX_AI_RESPONSE_BYTES),
            read_stream_bounded(proc.stderr, 16 * 1024),
        )
        await proc.wait()
        if proc.returncode != 0:
            err_text = err_res.data.decode("utf-8", errors="replace").strip()
            return False, err_text or f"Exit {proc.returncode}"
        if out_res.truncated:
            return False, "AI response exceeded the output limit."
        return True, out_res.data.decode("utf-8", errors="replace").strip()
    except asyncio.CancelledError:
        await stop_and_drain(proc)
        raise
    except Exception as exc:
        await stop_and_drain(proc)
        return False, str(exc)
