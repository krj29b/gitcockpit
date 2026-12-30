"""Workspace helpers: issue linking, PR formatting, repo notes, clipboard, and recent repos."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_BRANCH_ISSUE_RE = re.compile(r"(?:^|[/_\-\s])(?:issue[-_/]|#)(\d+)(?:$|[/_\-\s])", re.IGNORECASE)
_NOTES_FILENAME = "repo_notes.md"
_MAX_RECENT_REPOS = 20


def slugify_issue_branch(issue_id: int, title: str, max_slug_len: int = 40) -> str:
    """Build a valid git branch name like `issue-14-fix-parser-crash`."""
    slug = _SLUG_RE.sub("-", title.lower()).strip("-")
    if len(slug) > max_slug_len:
        slug = slug[:max_slug_len].rstrip("-")
    return f"issue-{issue_id}-{slug}" if slug else f"issue-{issue_id}"


def extract_branch_issue_ref(branch_name: str) -> int | None:
    """Extract an issue number from a branch name such as `issue-14-fix` or `fix/#14`."""
    match = _BRANCH_ISSUE_RE.search(branch_name)
    if match is None:
        return None
    return int(match.group(1))


def _check_outcome(entry: dict[str, object]) -> str:
    conclusion = str(entry.get("conclusion") or "").upper()
    state = str(entry.get("state") or entry.get("status") or "").upper()
    if conclusion in {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}:
        return "fail"
    if state in {"FAILURE", "ERROR"}:
        return "fail"
    if conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"} or state == "SUCCESS":
        return "pass"
    return "pending"


def summarize_pr_checks(rollup: object) -> str:
    """Summarize GitHub `statusCheckRollup` entries into a short table badge."""
    if not isinstance(rollup, list) or not rollup:
        return "--"
    counts = {"pass": 0, "fail": 0, "pending": 0}
    for item in rollup:
        if isinstance(item, dict):
            counts[_check_outcome(item)] += 1
    total = sum(counts.values())
    if total == 0:
        return "--"
    if counts["fail"]:
        return f"FAIL ({counts['fail']}/{total})"
    if counts["pending"]:
        return f"PENDING ({counts['pending']}/{total})"
    return f"PASS ({counts['pass']}/{total})"


def parse_gh_prs(raw_json: str) -> list[dict[str, object]]:
    """Parse `gh pr list --json ...` output into normalized PR records."""
    parsed = json.loads(raw_json)
    if not isinstance(parsed, list):
        raise ValueError("Expected a JSON list of pull requests.")
    result: list[dict[str, object]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        rollup = item.get("statusCheckRollup")
        checks = rollup if isinstance(rollup, list) else []
        result.append(
            {
                "number": int(item["number"]),
                "title": str(item.get("title", "")),
                "state": str(item.get("state", "OPEN")).lower(),
                "branch": str(item.get("headRefName", "")),
                "url": str(item.get("url", "")),
                "checks_summary": summarize_pr_checks(checks),
                "checks": [c for c in checks if isinstance(c, dict)],
            }
        )
    return result


def _format_pr_check(check: dict[str, object]) -> str:
    name = str(check.get("name") or check.get("context") or "check")
    status = str(check.get("conclusion") or check.get("state") or check.get("status") or "PENDING")
    return f"  - {name}: {status}"


def format_pr_detail(pr: dict[str, object]) -> str:
    """Format a pull request and its CI checks for the detail pane."""
    lines = [
        f"PR #{pr['number']} [{pr['state']}]",
        f"Title:  {pr['title']}",
        f"Branch: {pr['branch']}",
        f"Checks: {pr['checks_summary']}",
    ]
    url = str(pr.get("url") or "")
    if url:
        lines.append(f"URL:    {url}")
    checks = pr.get("checks")
    if isinstance(checks, list) and checks:
        lines.extend(["", "Status Checks:"])
        lines.extend(_format_pr_check(c) for c in checks if isinstance(c, dict))
    return "\n".join(lines)


def notes_path_for(git_dir: Path | None) -> Path | None:
    """Return the per-worktree scratchpad file path inside Git metadata."""
    return git_dir / _NOTES_FILENAME if git_dir is not None else None


def load_repo_notes(path: Path | None) -> str:
    """Read repo scratchpad text if present."""
    if path is None or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def save_repo_notes(path: Path | None, content: str) -> None:
    """Atomically save repo scratchpad text into Git metadata."""
    if path is None:
        raise ValueError("Notes are unavailable outside a Git working tree.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".repo_notes.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def detect_clipboard_command(platform_name: str | None = None) -> list[str] | None:
    """Return the platform clipboard writer command if available on PATH."""
    plat = platform_name or sys.platform
    candidates: list[list[str]]
    if plat == "darwin":
        candidates = [["pbcopy"]]
    elif plat == "win32":
        candidates = [["clip"]]
    else:
        candidates = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-b", "-i"]]
    for cmd in candidates:
        if shutil.which(cmd[0]) is not None:
            return cmd
    return None


async def copy_text_to_clipboard(
    text: str,
    *,
    fallback: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Copy text using a system clipboard tool, falling back to OSC 52 if provided."""
    cmd = detect_clipboard_command()
    if cmd is not None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate(text.encode("utf-8"))
            if proc.returncode == 0:
                return True, f"Copied: {text}"
            err = stderr.decode(errors="replace").strip()
            if fallback is not None:
                fallback(text)
                return True, f"Copied (terminal): {text}"
            return False, f"Clipboard command failed: {err or proc.returncode}"
        except OSError as exc:
            if fallback is not None:
                fallback(text)
                return True, f"Copied (terminal): {text}"
            return False, f"Clipboard error: {exc}"
    if fallback is not None:
        fallback(text)
        return True, f"Copied (terminal): {text}"
    return False, "No clipboard utility found."


def default_recent_repos_path() -> Path:
    """Default location for recently opened repositories."""
    override = os.environ.get("GITCOCKPIT_REPOS_FILE")
    if override:
        return Path(override)
    return Path.home() / ".config" / "gitcockpit" / "repos.json"


def load_recent_repos(path: Path | None = None) -> list[str]:
    """Load recent repository paths, ignoring corrupt or non-list files."""
    target = path or default_recent_repos_path()
    if not target.is_file():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, str) and item.strip()]


def record_recent_repo(
    repo_path: str | Path,
    path: Path | None = None,
    *,
    limit: int = _MAX_RECENT_REPOS,
) -> list[str]:
    """Move `repo_path` to the front of the recent repository list and persist it."""
    target = path or default_recent_repos_path()
    resolved = str(Path(repo_path).resolve())
    existing = [p for p in load_recent_repos(target) if p != resolved]
    updated = [resolved, *existing][:limit]
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".repos.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(updated, handle, indent=2)
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return updated
