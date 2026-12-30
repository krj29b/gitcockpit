"""JSON-backed local issue store inside per-worktree Git metadata."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class IssueStoreError(RuntimeError):
    """Base error for local issue storage failures."""


class IssueStoreUnavailableError(IssueStoreError):
    """Raised when local issue storage has no valid Git metadata directory."""


class IssueStoreCorruptError(IssueStoreError):
    """Raised when the local issue file is unreadable, invalid JSON, or fails validation."""


def _parse_gitdir_file(dot_git: Path, worktree_root: Path) -> Path | None:
    try:
        text = dot_git.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.lower().startswith("gitdir:"):
            raw = line.split(":", 1)[1].strip()
            if not raw:
                return None
            target = Path(raw)
            resolved = (
                target.resolve() if target.is_absolute() else (worktree_root / target).resolve()
            )
            return resolved if resolved.is_dir() else None
    return None


def _discover_git_metadata(start_path: Path) -> tuple[Path | None, Path | None]:
    """Locate (git_dir, worktree_root) by walking up from start_path; never fall back to working tree."""
    current = start_path.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return dot_git, candidate
        if dot_git.is_file():
            git_dir = _parse_gitdir_file(dot_git, candidate)
            if git_dir is not None:
                return git_dir, candidate
    return None, None


def _validate_issue_id(item: dict, seen_ids: set[int], source_desc: str) -> int:
    issue_id = item.get("id")
    if isinstance(issue_id, bool) or not isinstance(issue_id, int) or issue_id < 1:
        raise IssueStoreCorruptError(f"Invalid issue id in {source_desc}: {issue_id!r}.")
    if issue_id in seen_ids:
        raise IssueStoreCorruptError(f"Duplicate issue id {issue_id} in {source_desc}.")
    seen_ids.add(issue_id)
    return issue_id


def _validate_issue_item(item: object, seen_ids: set[int], source_desc: str) -> dict:
    if not isinstance(item, dict):
        raise IssueStoreCorruptError(f"Invalid record in {source_desc}: expected object.")
    issue_id = _validate_issue_id(item, seen_ids, source_desc)
    title = item.get("title")
    status = item.get("status")
    if not isinstance(title, str) or not title.strip() or status not in ("open", "closed"):
        raise IssueStoreCorruptError(f"Invalid title/status for #{issue_id} in {source_desc}.")
    body = item.get("body", "")
    label = item.get("label", "task")
    source = item.get("source", "local")
    if not isinstance(body, str) or not isinstance(label, str) or source != "local":
        raise IssueStoreCorruptError(f"Invalid issue fields for #{issue_id} in {source_desc}.")
    return {
        "id": issue_id,
        "title": title,
        "body": body,
        "label": label,
        "status": status,
        "source": "local",
    }


def _validate_issue_list(raw: object, source_desc: str) -> list[dict]:
    if not isinstance(raw, list):
        raise IssueStoreCorruptError(f"Invalid format in {source_desc}: expected JSON array.")
    seen_ids: set[int] = set()
    return [_validate_issue_item(item, seen_ids, source_desc) for item in raw]


def _read_validated_file(path: Path) -> list[dict]:
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IssueStoreCorruptError(f"Cannot read {path.name}: {exc}") from exc
    return _validate_issue_list(data, str(path))


class LocalIssueStore:
    """JSON-backed local issue tracker stored in `<git_dir>/local_issues.json`."""

    def __init__(
        self,
        repo_path: str | Path | None = None,
        *,
        git_dir: Path | None = None,
        worktree_root: Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.git_dir: Path | None = None
        self.worktree_root: Path | None = None
        self.store_path: Path | None = None
        if git_dir is not None:
            self.configure(
                git_dir=Path(git_dir),
                worktree_root=Path(worktree_root) if worktree_root is not None else None,
            )
        elif repo_path is not None:
            found_git, found_root = _discover_git_metadata(Path(repo_path))
            self.configure(git_dir=found_git, worktree_root=found_root)

    def configure(self, *, git_dir: Path | None, worktree_root: Path | None = None) -> None:
        """Bind storage to an authoritative Git metadata directory, or disable writes if absent."""
        with self._lock:
            resolved_git = git_dir.resolve() if git_dir is not None else None
            resolved_root = worktree_root.resolve() if worktree_root is not None else None
            if resolved_git is not None and resolved_git.is_dir():
                self.git_dir = resolved_git
                self.worktree_root = resolved_root
                self.store_path = resolved_git / "local_issues.json"
            else:
                self.git_dir = None
                self.worktree_root = resolved_root
                self.store_path = None

    @property
    def is_available(self) -> bool:
        return self.store_path is not None

    def _require_store_path(self) -> Path:
        if self.store_path is None:
            raise IssueStoreUnavailableError(
                "Local issue storage is unavailable outside a Git working tree."
            )
        return self.store_path

    def _load_unlocked(self) -> list[dict]:
        path = self._require_store_path()
        if not path.exists():
            return []
        return _read_validated_file(path)

    def _save_unlocked(self, issues: list[dict]) -> None:
        path = self._require_store_path()
        validated = _validate_issue_list(issues, str(path))
        payload = json.dumps(validated, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=".local_issues.",
            suffix=".tmp",
            text=True,
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            tmp_path.replace(path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def load(self) -> list[dict]:
        with self._transaction():
            return self._load_unlocked()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        # Lock a stable sidecar: replacing the JSON changes its file identity.
        # Closing the descriptor releases the OS lock, even on process exit.
        with self._lock:
            lock_path = self._require_store_path().with_suffix(".json.lock")
            try:
                with lock_path.open("a+b") as lock:
                    if sys.platform == "win32":
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    yield
            except OSError as exc:
                raise IssueStoreError(f"Local issue transaction failed: {exc}") from exc

    def save(self, issues: list[dict]) -> None:
        with self._transaction():
            self._save_unlocked(issues)

    def add_issue(self, title: str, body: str, label: str = "task") -> dict:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Issue title cannot be empty.")
        with self._transaction():
            issues = self._load_unlocked()
            next_id = max([i["id"] for i in issues], default=0) + 1
            issue = {
                "id": next_id,
                "title": clean_title,
                "body": body,
                "label": label or "task",
                "status": "open",
                "source": "local",
            }
            issues.append(issue)
            self._save_unlocked(issues)
            return issue

    def toggle_status(self, issue_id: int) -> bool:
        with self._transaction():
            issues = self._load_unlocked()
            for issue in issues:
                if issue["id"] == issue_id:
                    issue["status"] = "closed" if issue["status"] == "open" else "open"
                    self._save_unlocked(issues)
                    return True
            return False

    def update_issue(self, issue_id: int, title: str, body: str, label: str = "task") -> bool:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Issue title cannot be empty.")
        with self._transaction():
            issues = self._load_unlocked()
            for issue in issues:
                if issue["id"] == issue_id:
                    issue["title"] = clean_title
                    issue["body"] = body
                    issue["label"] = label or "task"
                    self._save_unlocked(issues)
                    return True
            return False

    def delete_issue(self, issue_id: int) -> bool:
        with self._transaction():
            issues = self._load_unlocked()
            remaining = [i for i in issues if i["id"] != issue_id]
            if len(remaining) == len(issues):
                return False
            self._save_unlocked(remaining)
            return True

    def find_legacy_paths(self, launch_path: Path | None = None) -> list[Path]:
        """Find legacy working-tree `local_issues.json` files eligible for migration."""
        if self.store_path is None:
            return []
        store_resolved = self.store_path.resolve()
        seen: set[Path] = set()
        found: list[Path] = []
        for base in (self.worktree_root, launch_path):
            if base is None:
                continue
            candidate = (base / "local_issues.json").resolve()
            if candidate == store_resolved or candidate in seen:
                continue
            seen.add(candidate)
            if candidate.is_file():
                found.append(candidate)
        return found

    def migrate_legacy_file(self, legacy_path: Path, *, remove_source: bool = True) -> int:
        """Import validated legacy issues into git metadata storage and remove the old file."""
        with self._transaction():
            self._require_store_path()
            legacy_issues = _read_validated_file(legacy_path)
            current_issues = self._load_unlocked()
            used_ids = {int(i["id"]) for i in current_issues}
            next_id = max(used_ids, default=0) + 1
            for item in legacy_issues:
                migrated = dict(item)
                if migrated["id"] in used_ids:
                    migrated["id"] = next_id
                    next_id += 1
                used_ids.add(migrated["id"])
                current_issues.append(migrated)
            self._save_unlocked(current_issues)
            if remove_source:
                legacy_path.unlink(missing_ok=True)
            return len(legacy_issues)
