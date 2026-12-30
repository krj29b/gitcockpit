"""Async wrapper around the git CLI."""

from __future__ import annotations

import asyncio
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .runner import (
    MAX_AI_DIFF_BYTES,
    MAX_PREVIEW_BYTES,
    MAX_SEARCH_BYTES,
    MAX_SEARCH_RESULTS,
    iter_bounded_lines,
    read_file_preview,
    read_stream_bounded,
    spawn_kwargs_for_process_group,
    stop_and_drain,
)

# Force untranslated git output so parsed text (e.g. "ahead 1", "no upstream branch") is stable.
GIT_ENV = {"LC_ALL": "C", "LANGUAGE": "C"}
_MAX_MATCH_CHARS = 300


@dataclass(frozen=True, slots=True)
class RepoContext:
    """Resolved Git repository context for a launch path."""

    launch_path: Path
    is_work_tree: bool
    worktree_root: Path | None
    git_dir: Path | None
    error: str = ""


@dataclass(frozen=True, slots=True)
class StatusEntry:
    """Single entry from `git status --porcelain=v1 -z`."""

    status: str
    path: str
    orig_path: str | None = None
    actionable: bool = True
    is_dir: bool = False

    @property
    def display_path(self) -> str:
        base = f"{self.orig_path} -> {self.path}" if self.orig_path else self.path
        return base if self.actionable else f"{base} [non-UTF-8 path]"


@dataclass(frozen=True, slots=True)
class StatusResult:
    """Outcome of querying repository status."""

    ok: bool
    entries: list[StatusEntry]
    error: str = ""
    raw: bytes = b""


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Outcome of a bounded full-text search."""

    hits: list[tuple[str, int, str]]
    truncated: bool = False
    error: str = ""


def _resolve_git_path(base: Path, raw: str) -> Path:
    if not raw:
        return base.resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        return (base / candidate).resolve()
    if candidate.exists():
        return candidate.resolve()
    return (base / raw).resolve()


def _decode_utf8_strict(raw: bytes) -> tuple[str, bool]:
    try:
        return raw.decode("utf-8", errors="strict"), True
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), False


def _decode_status_token(
    token: bytes,
    next_token: bytes | None,
) -> tuple[StatusEntry | None, bool]:
    if len(token) < 4:
        return None, False
    status = token[:2].decode("ascii", errors="replace")
    path, path_ok = _decode_utf8_strict(token[3:])
    orig_path: str | None = None
    orig_ok = True
    consumed_next = False
    if ("R" in status or "C" in status) and next_token is not None:
        orig_path, orig_ok = _decode_utf8_strict(next_token)
        consumed_next = True
    entry = StatusEntry(
        status=status,
        path=path,
        orig_path=orig_path,
        actionable=path_ok and orig_ok,
        is_dir=path.endswith("/"),
    )
    return entry, consumed_next


class AsyncGitHelper:
    """Async repository adapter enforcing worktree context, literal pathspecs, and serialized writes."""

    def __init__(self, repo_path: str = ".") -> None:
        self.launch_path = Path(repo_path).resolve()
        self.repo_path = str(self.launch_path)
        self.git_dir: Path | None = None
        self.context: RepoContext | None = None
        self._write_lock = asyncio.Lock()

    async def run_git_bytes(
        self,
        *args: str,
        cwd: str | None = None,
        max_bytes: int | None = None,
    ) -> tuple[bool, bytes, bytes, bool]:
        """Run git and return (ok, stdout_bytes, stderr_bytes, truncated)."""
        target_cwd = cwd or self.repo_path
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                target_cwd,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, **GIT_ENV},
                **spawn_kwargs_for_process_group(),  # type: ignore[arg-type]
            )
        except FileNotFoundError:
            return False, b"", b"Git executable ('git') not found on PATH.", False
        except Exception as exc:
            return False, b"", str(exc).encode("utf-8", errors="replace"), False

        try:
            if max_bytes is None:
                stdout, stderr = await proc.communicate()
                return proc.returncode == 0, stdout, stderr, False
            out_res, err_res = await asyncio.gather(
                read_stream_bounded(proc.stdout, max_bytes),
                read_stream_bounded(proc.stderr, 64 * 1024),
            )
            await proc.wait()
            return proc.returncode == 0, out_res.data, err_res.data, out_res.truncated
        except asyncio.CancelledError:
            await stop_and_drain(proc)
            raise

    async def run_git(self, *args: str) -> tuple[bool, str]:
        ok, stdout, stderr, _ = await self.run_git_bytes(*args)
        if ok:
            return True, stdout.decode("utf-8", errors="replace").rstrip()
        return False, stderr.decode("utf-8", errors="replace").strip()

    async def run_git_literal(self, *args: str) -> tuple[bool, str]:
        return await self.run_git("--literal-pathspecs", *args)

    async def run_git_bounded_text(
        self,
        *args: str,
        max_bytes: int = MAX_PREVIEW_BYTES,
    ) -> tuple[bool, str, bool]:
        ok, stdout, stderr, truncated = await self.run_git_bytes(*args, max_bytes=max_bytes)
        if ok:
            return True, stdout.decode("utf-8", errors="replace").rstrip(), truncated
        return False, stderr.decode("utf-8", errors="replace").strip(), False

    async def resolve_context(self) -> RepoContext:
        """Resolve the single authoritative worktree root and git metadata directory."""
        ok, stdout, stderr, _ = await self.run_git_bytes(
            "rev-parse",
            "--is-inside-work-tree",
            "--show-cdup",
            "--path-format=relative",
            "--git-dir",
            cwd=str(self.launch_path),
        )
        text = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace").strip()
        lines = text.splitlines()
        if lines and lines[0].strip() == "false":
            ctx = RepoContext(
                launch_path=self.launch_path,
                is_work_tree=False,
                worktree_root=None,
                git_dir=None,
                error="Repository has no working tree (bare repository or inside .git).",
            )
            self.context = ctx
            self.git_dir = None
            return ctx
        if not ok or len(lines) < 3 or lines[0].strip() != "true":
            ctx = RepoContext(
                launch_path=self.launch_path,
                is_work_tree=False,
                worktree_root=None,
                git_dir=None,
                error=err or f"Not a Git repository: {self.launch_path}",
            )
            self.context = ctx
            self.git_dir = None
            return ctx

        worktree_root = _resolve_git_path(self.launch_path, lines[1])
        git_dir = _resolve_git_path(self.launch_path, lines[2])
        ctx = RepoContext(
            launch_path=self.launch_path,
            is_work_tree=True,
            worktree_root=worktree_root,
            git_dir=git_dir,
        )
        self.context = ctx
        self.repo_path = str(worktree_root)
        self.git_dir = git_dir
        return ctx

    async def _ensure_context(self) -> RepoContext:
        if self.context is not None:
            return self.context
        return await self.resolve_context()

    async def is_git_repo(self) -> bool:
        ctx = await self.resolve_context()
        return ctx.is_work_tree

    async def get_repo_name(self) -> str:
        ctx = await self._ensure_context()
        if ctx.worktree_root is not None:
            return ctx.worktree_root.name
        return self.launch_path.name

    async def get_current_branch(self) -> str:
        ok, branch = await self.run_git("branch", "--show-current")
        return branch if ok and branch else "HEAD (detached)"

    async def get_head_hash(self) -> str:
        ok, sha = await self.run_git("rev-parse", "HEAD")
        return sha.strip() if ok else ""

    async def get_remotes(self) -> list[str]:
        ok, out = await self.run_git("remote")
        if not ok or not out:
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]

    async def get_branches(self) -> list[dict[str, str]]:
        ok, out = await self.run_git(
            "branch",
            "-a",
            "--format=%(HEAD)|%(refname:short)|%(objectname:short)|%(upstream:track)|%(subject)",
        )
        branches = []
        if not ok or not out:
            return branches
        for line in out.splitlines():
            parts = line.split("|", 4)
            if len(parts) == 5:
                branches.append(
                    {
                        "current": parts[0].strip() == "*",
                        "name": parts[1].strip(),
                        "hash": parts[2].strip(),
                        "sync": parts[3].strip().strip("[]"),
                        "subject": parts[4].strip(),
                    }
                )
        return branches

    async def switch_branch(self, branch_name: str) -> tuple[bool, str]:
        if branch_name.endswith("/HEAD"):
            return False, "Cannot switch directly to a remote HEAD pointer."
        async with self._write_lock:
            ok, out = await self.run_git("switch", branch_name)
            if not ok and "/" in branch_name:
                ok, out = await self.run_git("switch", "-t", branch_name)
            return ok, out

    async def create_branch(self, branch_name: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("switch", "-c", branch_name)

    async def delete_branch(self, branch_name: str, force: bool = False) -> tuple[bool, str]:
        flag = "-D" if force else "-d"
        async with self._write_lock:
            return await self.run_git("branch", flag, branch_name)

    async def pull(self) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("pull")

    async def push(self) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("push")

    async def push_set_upstream(self, remote: str, branch: str) -> tuple[bool, str]:
        async with self._write_lock:
            current = await self.get_current_branch()
            if current != branch:
                return False, f"Current branch changed to '{current}'; push cancelled."
            return await self.run_git("push", "-u", remote, branch)

    async def fetch(self) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("fetch", "--all", "--prune")

    async def stage_all(self) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("add", "-A")

    async def unstage_all(self) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("reset")

    @staticmethod
    def _parse_porcelain_z(raw: bytes) -> list[StatusEntry]:
        tokens = raw.split(b"\x00")
        entries: list[StatusEntry] = []
        idx = 0
        while idx < len(tokens):
            token = tokens[idx]
            idx += 1
            if not token:
                continue
            next_token = tokens[idx] if idx < len(tokens) else None
            entry, consumed = _decode_status_token(token, next_token)
            if consumed:
                idx += 1
            if entry is not None:
                entries.append(entry)
        return entries

    async def get_status_result(self) -> StatusResult:
        """Query porcelain v1 -z status, distinguishing clean tree from unavailable/failed status."""
        ctx = await self._ensure_context()
        if not ctx.is_work_tree:
            return StatusResult(ok=False, entries=[], error=ctx.error or "Not in a working tree.")
        ok, stdout, stderr, _ = await self.run_git_bytes(
            "status", "--porcelain=v1", "-z", "--untracked-files=all"
        )
        if not ok:
            err = stderr.decode("utf-8", errors="replace").strip() or "git status failed"
            return StatusResult(ok=False, entries=[], error=err)
        return StatusResult(ok=True, entries=self._parse_porcelain_z(stdout), raw=stdout)

    async def get_status_snapshot(self) -> tuple[bool, bytes]:
        """Return raw porcelain-z bytes for lightweight change detection."""
        ctx = await self._ensure_context()
        if not ctx.is_work_tree:
            return False, b""
        ok, stdout, _, _ = await self.run_git_bytes(
            "status", "--porcelain=v1", "-z", "--untracked-files=all"
        )
        return ok, stdout if ok else b""

    async def get_status_files(self) -> list[dict[str, str]]:
        res = await self.get_status_result()
        if not res.ok:
            return []
        return [
            {"status": e.status, "path": e.path, "orig_path": e.orig_path or ""}
            for e in res.entries
        ]

    async def _validate_discard_target(
        self, filepath: str
    ) -> tuple[StatusEntry | None, str | None]:
        if not filepath or filepath.endswith("/") or (Path(self.repo_path) / filepath).is_dir():
            return None, f"Refusing to discard directory '{filepath}' in single-file action."
        status_res = await self.get_status_result()
        if not status_res.ok:
            return None, f"Cannot discard: {status_res.error}"
        entry = next((e for e in status_res.entries if e.path == filepath), None)
        if entry is None:
            return None, f"'{filepath}' is no longer in git status."
        if not entry.actionable or entry.is_dir:
            return None, f"Cannot safely discard '{filepath}'."
        return entry, None

    async def discard(self, status_code: str, filepath: str) -> tuple[bool, str]:
        """Discard unstaged changes (restore) or delete an untracked file (clean) literally."""
        await self._ensure_context()
        async with self._write_lock:
            entry, err = await self._validate_discard_target(filepath)
            if entry is None:
                return False, err or "Discard rejected."
            if status_code == "??":
                if entry.status != "??":
                    return False, f"Status for '{filepath}' changed to '{entry.status}'; aborted."
                return await self.run_git_literal("clean", "-f", "--", filepath)
            if entry.status == "??" or len(entry.status) < 2 or entry.status[1] == " ":
                return False, f"No unstaged changes to discard in {filepath}"
            return await self.run_git_literal("restore", "--", filepath)

    async def get_in_progress_ops(self) -> set[str]:
        """Return git operations currently in progress in this worktree's git directory."""
        ctx = await self._ensure_context()
        if ctx.git_dir is None:
            return set()
        g = ctx.git_dir
        ops: set[str] = set()
        if (g / "MERGE_HEAD").exists():
            ops.add("merge")
        if (
            (g / "REBASE_HEAD").exists()
            or (g / "rebase-merge").exists()
            or (g / "rebase-apply").exists()
        ):
            ops.add("rebase")
        if (g / "CHERRY_PICK_HEAD").exists():
            ops.add("cherry-pick")
        if (g / "REVERT_HEAD").exists():
            ops.add("revert")
        if (g / "BISECT_LOG").exists():
            ops.add("bisect")
        return ops

    async def _run_guarded(
        self,
        command: str,
        *args: str,
        expected_head: str | None = None,
        expected_oid: str | None = None,
    ) -> tuple[bool, str]:
        """Reject stale confirmations and leave conflict recovery to the user."""
        await self._ensure_context()
        async with self._write_lock:
            active = await self.get_in_progress_ops()
            if active:
                joined = ", ".join(sorted(active))
                return (
                    False,
                    f"Cannot start {command}: {joined} already in progress. Resolve or abort it first.",
                )
            if expected_head is not None:
                actual_head = await self.get_current_branch()
                if actual_head != expected_head:
                    return (
                        False,
                        f"HEAD changed from '{expected_head}' to '{actual_head}'; {command} cancelled.",
                    )
            if expected_oid is not None and await self.get_head_hash() != expected_oid:
                return False, f"HEAD moved since confirmation. Refresh and confirm {command} again."
            ok, out = await self.run_git(command, *args)
            # Even a new marker may belong to another process that won the race.
            if not ok and command in await self.get_in_progress_ops():
                return False, (
                    f"{out}\n{command} in progress. Inspect git status before choosing "
                    f"git {command} --continue or git {command} --abort."
                )
            return ok, out

    async def cherry_pick(self, commit_hash: str) -> tuple[bool, str]:
        return await self._run_guarded("cherry-pick", commit_hash)

    async def revert(self, commit_hash: str) -> tuple[bool, str]:
        return await self._run_guarded("revert", "--no-edit", commit_hash)

    async def merge(
        self, branch: str, *, expected_head: str | None = None, expected_oid: str | None = None
    ) -> tuple[bool, str]:
        return await self._run_guarded(
            "merge", "--no-edit", branch, expected_head=expected_head, expected_oid=expected_oid
        )

    async def rebase(
        self, branch: str, *, expected_head: str | None = None, expected_oid: str | None = None
    ) -> tuple[bool, str]:
        return await self._run_guarded(
            "rebase", branch, expected_head=expected_head, expected_oid=expected_oid
        )

    async def reset(self, mode: str, commit_hash: str) -> tuple[bool, str]:
        if mode not in ("soft", "mixed", "hard"):
            return False, f"Unknown reset mode: {mode}"
        async with self._write_lock:
            return await self.run_git("reset", f"--{mode}", commit_hash)

    async def get_tags(self) -> list[dict[str, str]]:
        ok, out = await self.run_git(
            "tag",
            "-l",
            "--sort=-creatordate",
            "--format=%(refname:short)|%(objectname:short)|%(creatordate:short)|%(subject)",
        )
        tags = []
        if not ok or not out:
            return tags
        for line in out.splitlines():
            parts = line.split("|", 3)
            if len(parts) == 4:
                tags.append(
                    {"name": parts[0], "hash": parts[1], "date": parts[2], "subject": parts[3]}
                )
        return tags

    async def create_tag(self, name: str, message: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("tag", "-a", name, "-m", message or name)

    async def delete_tag(self, name: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("tag", "-d", name)

    async def push_tag(self, name: str, remote: str = "origin") -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("push", remote, name)

    async def show_tag(self, name: str) -> str:
        ok, out, truncated = await self.run_git_bounded_text("show", name)
        if not ok:
            return f"Error loading tag {name}:\n{out}"
        return f"{out}\n\n... [Truncated at {MAX_PREVIEW_BYTES // 1024} KiB]" if truncated else out

    @staticmethod
    def _parse_grep_line(line: str, *, has_col: bool) -> tuple[str, int, str] | None:
        splits = 3 if has_col else 2
        parts = line.split(":", splits)
        if len(parts) != splits + 1 or not parts[1].isdigit():
            return None
        snippet = parts[-1].strip()
        if len(snippet) > _MAX_MATCH_CHARS:
            snippet = f"{snippet[:_MAX_MATCH_CHARS]}..."
        return parts[0], int(parts[1]), snippet

    async def _run_bounded_search(
        self,
        cmd: list[str],
        *,
        has_col: bool,
        max_results: int,
        max_bytes: int,
    ) -> SearchResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=self.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, **GIT_ENV},
                **spawn_kwargs_for_process_group(),  # type: ignore[arg-type]
            )
        except OSError as exc:
            return SearchResult(hits=[], truncated=False, error=str(exc))

        hits: list[tuple[str, int, str]] = []
        errors = asyncio.create_task(read_stream_bounded(proc.stderr, 64 * 1024))
        try:
            async for line in iter_bounded_lines(proc.stdout, max_bytes):
                if line is None:
                    break
                parsed = self._parse_grep_line(
                    line.decode("utf-8", errors="replace"), has_col=has_col
                )
                if parsed is not None:
                    hits.append(parsed)
                    if len(hits) >= max_results:
                        break
            else:
                stderr = await errors
                if await proc.wait() not in (0, 1):
                    return SearchResult(
                        hits=[],
                        error=stderr.data.decode("utf-8", errors="replace").strip()
                        or "Search failed",
                    )
                return SearchResult(hits=hits)
            return SearchResult(hits=hits, truncated=True)
        finally:
            errors.cancel()
            await asyncio.gather(errors, return_exceptions=True)
            await stop_and_drain(proc)

    async def search_repo_result(
        self,
        query: str,
        *,
        max_results: int = MAX_SEARCH_RESULTS,
        max_bytes: int = MAX_SEARCH_BYTES,
    ) -> SearchResult:
        """Full-text search using ripgrep if available, otherwise git grep, bounded in memory."""
        await self._ensure_context()
        q = query.strip()
        if not q:
            return SearchResult(hits=[])
        if shutil.which("rg"):
            cmd = ["rg", "--vimgrep", "--no-heading", "--max-count", str(max_results), "--", q]
            return await self._run_bounded_search(
                cmd, has_col=True, max_results=max_results, max_bytes=max_bytes
            )
        cmd = ["git", "-C", self.repo_path, "grep", "-n", "--", q]
        return await self._run_bounded_search(
            cmd, has_col=False, max_results=max_results, max_bytes=max_bytes
        )

    async def search_repo(self, query: str) -> list[tuple[str, int, str]]:
        return (await self.search_repo_result(query)).hits

    async def scan_todos(
        self, *, max_results: int = MAX_SEARCH_RESULTS
    ) -> list[tuple[str, int, str]]:
        await self._ensure_context()
        cmd = ["git", "-C", self.repo_path, "grep", "-n", "-E", r"(TODO|FIXME|HACK):?"]
        res = await self._run_bounded_search(
            cmd, has_col=False, max_results=max_results, max_bytes=MAX_SEARCH_BYTES
        )
        return res.hits

    def _rel(self, filepath: str) -> str:
        try:
            return Path(filepath).resolve().relative_to(Path(self.repo_path).resolve()).as_posix()
        except ValueError:
            return filepath

    async def get_blame(self, filepath: str) -> str:
        await self._ensure_context()
        ok, out, truncated = await self.run_git_bounded_text(
            "--literal-pathspecs", "blame", "--date=short", "--", self._rel(filepath)
        )
        if not ok:
            return f"Blame unavailable:\n{out}"
        return f"{out}\n\n... [Truncated at {MAX_PREVIEW_BYTES // 1024} KiB]" if truncated else out

    async def get_file_history(self, filepath: str) -> str:
        await self._ensure_context()
        ok, out, truncated = await self.run_git_bounded_text(
            "--literal-pathspecs", "log", "-n", "30", "-p", "--", self._rel(filepath)
        )
        if not ok:
            return f"History unavailable:\n{out}"
        return f"{out}\n\n... [Truncated at {MAX_PREVIEW_BYTES // 1024} KiB]" if truncated else out

    async def get_last_commit_message(self) -> str:
        ok, out = await self.run_git("log", "-1", "--pretty=%B")
        return out if ok else ""

    async def get_stashes(self) -> list[dict[str, str]]:
        ok, out = await self.run_git("stash", "list", "--pretty=format:%gd|%ar|%gs")
        stashes = []
        if not ok or not out:
            return stashes
        for line in out.splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3:
                stashes.append({"ref": parts[0], "date": parts[1], "message": parts[2]})
        return stashes

    async def stash_push(self, message: str = "") -> tuple[bool, str]:
        args = ["stash", "push"]
        if message:
            args += ["-m", message]
        async with self._write_lock:
            return await self.run_git(*args)

    @staticmethod
    def _stash_arg(ref: str) -> str:
        """`stash@{N}` -> `N`: braces get mangled by some Windows git builds."""
        return ref[ref.index("{") + 1 : ref.rindex("}")] if "{" in ref else ref

    async def stash_show(self, ref: str) -> str:
        ok, out, truncated = await self.run_git_bounded_text(
            "stash", "show", "-p", self._stash_arg(ref)
        )
        if not ok:
            return f"Error loading {ref}:\n{out}"
        return f"{out}\n\n... [Truncated at {MAX_PREVIEW_BYTES // 1024} KiB]" if truncated else out

    async def stash_pop(self, ref: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("stash", "pop", self._stash_arg(ref))

    async def stash_apply(self, ref: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("stash", "apply", self._stash_arg(ref))

    async def stash_drop(self, ref: str) -> tuple[bool, str]:
        async with self._write_lock:
            return await self.run_git("stash", "drop", self._stash_arg(ref))

    async def get_commits(self, limit: int = 100, skip: int = 0) -> list[dict[str, str]]:
        ok, out = await self.run_git(
            "log",
            "-n",
            str(limit),
            "--skip",
            str(skip),
            "--pretty=format:%H|%h|%an|%ar|%s",
        )
        commits = []
        if not ok or not out:
            return commits
        for line in out.splitlines():
            parts = line.split("|", 4)
            if len(parts) == 5:
                commits.append(
                    {
                        "full_hash": parts[0],
                        "hash": parts[1],
                        "author": parts[2],
                        "date": parts[3],
                        "subject": parts[4],
                    }
                )
        return commits

    async def get_commit_diff(self, commit_hash: str) -> str:
        ok, out, truncated = await self.run_git_bounded_text(
            "show", "--stat", "--patch", commit_hash
        )
        if not ok:
            return f"Error loading commit {commit_hash}:\n{out}"
        return f"{out}\n\n... [Truncated at {MAX_PREVIEW_BYTES // 1024} KiB]" if truncated else out

    async def _read_untracked_preview(self, filepath: str) -> str | None:
        full_path = Path(self.repo_path) / filepath
        if not full_path.is_file():
            return None
        try:
            preview = await asyncio.to_thread(read_file_preview, full_path)
            if preview.is_binary:
                return preview.text
            return f"[Untracked File: {filepath}]\n\n{preview.text}"
        except Exception as exc:
            return f"Could not read file: {exc}"

    async def get_file_diff(self, filepath: str, orig_path: str | None = None) -> str:
        await self._ensure_context()
        paths = [orig_path, filepath] if orig_path else [filepath]
        for extra in (["HEAD"], ["--cached"]):
            ok, out, truncated = await self.run_git_bounded_text(
                "--literal-pathspecs", "diff", *extra, "--", *paths
            )
            if ok and out:
                return (
                    f"{out}\n\n... [Diff truncated at {MAX_PREVIEW_BYTES // 1024} KiB]"
                    if truncated
                    else out
                )
        untracked = await self._read_untracked_preview(filepath)
        return untracked if untracked is not None else "No diff available."

    async def has_staged_changes(self) -> bool:
        """False only when git confirms that the index matches HEAD."""
        matches_head, _ = await self.run_git("diff", "--cached", "--quiet")
        return not matches_head

    async def get_staged_diff(self, max_bytes: int = MAX_AI_DIFF_BYTES) -> tuple[bool, str, bool]:
        """Read staged diff bounded by max_bytes, surfacing git failures explicitly."""
        await self._ensure_context()
        ok, stdout, stderr, truncated = await self.run_git_bytes(
            "diff", "--cached", max_bytes=max_bytes
        )
        if not ok:
            err = stderr.decode("utf-8", errors="replace").strip() or "git diff --cached failed"
            return False, err, False
        return True, stdout.decode("utf-8", errors="replace"), truncated

    async def toggle_stage(
        self,
        status_code: str,
        filepath: str,
        orig_path: str | None = None,
    ) -> tuple[bool, str]:
        await self._ensure_context()
        async with self._write_lock:
            index_state = status_code[0] if status_code else " "
            if index_state not in (" ", "?"):
                paths = [orig_path, filepath] if orig_path else [filepath]
                if not await self.get_head_hash():
                    ok, out = await self.run_git_literal("rm", "--cached", "--", *paths)
                else:
                    ok, out = await self.run_git_literal("restore", "--staged", "--", *paths)
                return ok, f"Unstaged {filepath}" if ok else out
            ok, out = await self.run_git_literal("add", "--", filepath)
            return ok, f"Staged {filepath}" if ok else out

    async def commit(self, message: str, amend: bool = False) -> tuple[bool, str]:
        async with self._write_lock:
            if amend:
                return await self.run_git("commit", "--amend", "-m", message)
            return await self.run_git("commit", "-m", message)
