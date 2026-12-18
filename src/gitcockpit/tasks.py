"""Task detection, pre-commit check detection, and optional AI commit drafting."""

import asyncio
import json
import os
import re
import shlex
import shutil
import tomllib
from pathlib import Path

MAX_AI_DIFF_CHARS = 8000
_MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?!=)")


def _makefile_tasks(root: Path) -> list[dict[str, object]]:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return []
    tasks: list[dict[str, object]] = []
    for line in makefile.read_text(encoding="utf-8", errors="replace").splitlines():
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
    for line in justfile.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _MAKE_TARGET_RE.match(line)
        if match and not match.group(1).startswith("_"):
            name = match.group(1)
            tasks.append({"source": "justfile", "name": name, "cmd": ["just", name]})
    return tasks


def _package_json_tasks(root: Path) -> list[dict[str, object]]:
    pkg = root / "package.json"
    if not pkg.is_file():
        return []
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
    except Exception:
        return []
    scripts = data.get("scripts", {})
    if not isinstance(scripts, dict):
        return []
    return [
        {"source": "package.json", "name": str(name), "cmd": ["npm", "run", str(name)]}
        for name in scripts
    ]


def _pyproject_tasks(root: Path) -> list[dict[str, object]]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except Exception:
        return []
    tasks: list[dict[str, object]] = []
    scripts = data.get("project", {}).get("scripts", {})
    if isinstance(scripts, dict):
        for name in scripts:
            tasks.append({"source": "pyproject.toml", "name": str(name), "cmd": [str(name)]})
    tool = data.get("tool", {})
    if "pytest" in tool or (root / "tests").is_dir():
        tasks.append({"source": "pyproject.toml", "name": "pytest", "cmd": ["pytest", "-q"]})
    if "ruff" in tool:
        tasks.append(
            {"source": "pyproject.toml", "name": "ruff check", "cmd": ["ruff", "check", "."]}
        )
    return tasks


def detect_tasks(repo_path: str | Path) -> list[dict[str, object]]:
    """Detect runnable project tasks from Makefile, justfile, package.json, and pyproject.toml."""
    root = Path(repo_path)
    return [
        *_makefile_tasks(root),
        *_justfile_tasks(root),
        *_package_json_tasks(root),
        *_pyproject_tasks(root),
    ]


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


def resolve_llm_command() -> list[str] | None:
    """Resolve optional LLM command from GIT_BROWSER_LLM_CMD or local ollama."""
    configured = os.environ.get("GIT_BROWSER_LLM_CMD", "").strip()
    if configured:
        return shlex.split(configured)
    if shutil.which("ollama"):
        return ["ollama", "run", "llama3.2"]
    return None


async def draft_commit_message(diff: str, cmd: list[str], cwd: str) -> tuple[bool, str]:
    """Pipe a truncated staged diff to an LLM CLI command to draft a commit message."""
    if not diff.strip():
        return False, "No staged diff to summarize."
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
        )
        stdout, stderr = await proc.communicate(input=prompt.encode("utf-8"))
        if proc.returncode != 0:
            return False, stderr.decode(
                "utf-8", errors="replace"
            ).strip() or f"Exit {proc.returncode}"
        return True, stdout.decode("utf-8", errors="replace").strip()
    except Exception as e:
        return False, str(e)
