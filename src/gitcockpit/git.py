"""Async wrapper around the git CLI."""

import asyncio
import os
import shutil
from pathlib import Path

# Force untranslated git output so parsed text (e.g. "ahead 1", "no upstream branch") is stable.
GIT_ENV = {"LC_ALL": "C", "LANGUAGE": "C"}


class AsyncGitHelper:
    def __init__(self, repo_path: str = ".") -> None:
        self.repo_path = str(Path(repo_path).resolve())

    async def run_git(self, *args: str) -> tuple[bool, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                self.repo_path,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, **GIT_ENV},
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode == 0:
                return True, stdout.decode("utf-8", errors="replace").rstrip()
            return False, stderr.decode("utf-8", errors="replace").strip()
        except Exception as e:
            return False, str(e)

    async def is_git_repo(self) -> bool:
        ok, _ = await self.run_git("rev-parse", "--is-inside-work-tree")
        return ok

    async def get_repo_name(self) -> str:
        ok, root = await self.run_git("rev-parse", "--show-toplevel")
        return Path(root).name if ok else Path(self.repo_path).name

    async def get_current_branch(self) -> str:
        ok, branch = await self.run_git("branch", "--show-current")
        return branch if ok and branch else "HEAD (detached)"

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
        ok, out = await self.run_git("switch", branch_name)
        if not ok and "/" in branch_name:
            ok, out = await self.run_git("switch", "-t", branch_name)
        return ok, out

    async def create_branch(self, branch_name: str) -> tuple[bool, str]:
        return await self.run_git("switch", "-c", branch_name)

    async def delete_branch(self, branch_name: str, force: bool = False) -> tuple[bool, str]:
        flag = "-D" if force else "-d"
        return await self.run_git("branch", flag, branch_name)

    async def pull(self) -> tuple[bool, str]:
        return await self.run_git("pull")

    async def push(self) -> tuple[bool, str]:
        ok, out = await self.run_git("push")
        if not ok and "no upstream branch" in out.lower():
            branch = await self.get_current_branch()
            if branch and not branch.startswith("HEAD"):
                return await self.run_git("push", "-u", "origin", branch)
        return ok, out

    async def fetch(self) -> tuple[bool, str]:
        return await self.run_git("fetch", "--all", "--prune")

    async def stage_all(self) -> tuple[bool, str]:
        return await self.run_git("add", "-A")

    async def unstage_all(self) -> tuple[bool, str]:
        return await self.run_git("reset")

    async def discard(self, status_code: str, filepath: str) -> tuple[bool, str]:
        """Discard unstaged changes (restore) or delete an untracked file (clean)."""
        if status_code == "??":
            return await self.run_git("clean", "-f", "--", filepath)
        if len(status_code) < 2 or status_code[1] == " ":
            return False, f"No unstaged changes to discard in {filepath}"
        return await self.run_git("restore", "--", filepath)

    async def cherry_pick(self, commit_hash: str) -> tuple[bool, str]:
        return await self._run_or_abort("cherry-pick", commit_hash)

    async def revert(self, commit_hash: str) -> tuple[bool, str]:
        return await self._run_or_abort("revert", "--no-edit", commit_hash)

    async def _run_or_abort(self, command: str, *args: str) -> tuple[bool, str]:
        """Run cherry-pick/revert; on failure (e.g. conflict) abort to leave a clean tree."""
        ok, out = await self.run_git(command, *args)
        if ok:
            return ok, out
        await self.run_git(command, "--abort")
        return False, f"{out}\n(operation aborted, working tree restored)"

    async def merge(self, branch: str) -> tuple[bool, str]:
        return await self._run_or_abort("merge", "--no-edit", branch)

    async def rebase(self, branch: str) -> tuple[bool, str]:
        return await self._run_or_abort("rebase", branch)

    async def reset(self, mode: str, commit_hash: str) -> tuple[bool, str]:
        if mode not in ("soft", "mixed", "hard"):
            return False, f"Unknown reset mode: {mode}"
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
        return await self.run_git("tag", "-a", name, "-m", message or name)

    async def delete_tag(self, name: str) -> tuple[bool, str]:
        return await self.run_git("tag", "-d", name)

    async def push_tag(self, name: str) -> tuple[bool, str]:
        return await self.run_git("push", "origin", name)

    async def show_tag(self, name: str) -> str:
        ok, out = await self.run_git("show", name)
        return out if ok else f"Error loading tag {name}:\n{out}"

    async def search_repo(self, query: str) -> list[tuple[str, int, str]]:
        """Full-text search using ripgrep if available, otherwise git grep."""
        q = query.strip()
        if not q:
            return []
        if shutil.which("rg"):
            proc = await asyncio.create_subprocess_exec(
                "rg",
                "--vimgrep",
                "--no-heading",
                "--max-count",
                "200",
                "--",
                q,
                cwd=self.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode not in (0, 1):
                return []
            return self._parse_grep_lines(stdout.decode("utf-8", errors="replace"), has_col=True)
        ok, out = await self.run_git("grep", "-n", "--", q)
        return self._parse_grep_lines(out, has_col=False) if ok and out else []

    async def scan_todos(self) -> list[tuple[str, int, str]]:
        ok, out = await self.run_git("grep", "-n", "-E", r"(TODO|FIXME|HACK):?")
        return self._parse_grep_lines(out, has_col=False) if ok and out else []

    @staticmethod
    def _parse_grep_lines(text: str, *, has_col: bool) -> list[tuple[str, int, str]]:
        hits: list[tuple[str, int, str]] = []
        splits = 3 if has_col else 2
        for line in text.splitlines():
            parts = line.split(":", splits)
            if len(parts) == splits + 1 and parts[1].isdigit():
                hits.append((parts[0], int(parts[1]), parts[-1].strip()))
        return hits

    def _rel(self, filepath: str) -> str:
        try:
            return Path(filepath).resolve().relative_to(self.repo_path).as_posix()
        except ValueError:
            return filepath

    async def get_blame(self, filepath: str) -> str:
        ok, out = await self.run_git("blame", "--date=short", "--", self._rel(filepath))
        return out if ok else f"Blame unavailable:\n{out}"

    async def get_file_history(self, filepath: str) -> str:
        ok, out = await self.run_git("log", "-n", "30", "-p", "--", self._rel(filepath))
        return out if ok else f"History unavailable:\n{out}"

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
        return await self.run_git(*args)

    @staticmethod
    def _stash_arg(ref: str) -> str:
        """`stash@{N}` -> `N`: braces get mangled by some Windows git builds."""
        return ref[ref.index("{") + 1 : ref.rindex("}")] if "{" in ref else ref

    async def stash_show(self, ref: str) -> str:
        ok, out = await self.run_git("stash", "show", "-p", self._stash_arg(ref))
        return out if ok else f"Error loading {ref}:\n{out}"

    async def stash_pop(self, ref: str) -> tuple[bool, str]:
        return await self.run_git("stash", "pop", self._stash_arg(ref))

    async def stash_apply(self, ref: str) -> tuple[bool, str]:
        return await self.run_git("stash", "apply", self._stash_arg(ref))

    async def stash_drop(self, ref: str) -> tuple[bool, str]:
        return await self.run_git("stash", "drop", self._stash_arg(ref))

    async def get_commits(self, limit: int = 100, skip: int = 0) -> list[dict[str, str]]:
        ok, out = await self.run_git(
            "log",
            "-n",
            str(limit),
            "--skip",
            str(skip),
            "--pretty=format:%h|%an|%ar|%s",
        )
        commits = []
        if not ok or not out:
            return commits
        for line in out.splitlines():
            parts = line.split("|", 3)
            if len(parts) == 4:
                commits.append(
                    {
                        "hash": parts[0],
                        "author": parts[1],
                        "date": parts[2],
                        "subject": parts[3],
                    }
                )
        return commits

    async def get_commit_diff(self, commit_hash: str) -> str:
        ok, out = await self.run_git("show", "--stat", "--patch", commit_hash)
        return out if ok else f"Error loading commit {commit_hash}:\n{out}"

    async def get_status_files(self) -> list[dict[str, str]]:
        ok, out = await self.run_git("status", "--porcelain")
        files = []
        if not ok or not out:
            return files
        for line in out.splitlines():
            if len(line) >= 4:
                status = line[:2]
                filepath = line[3:].strip().strip('"')
                files.append({"status": status, "path": filepath})
        return files

    async def get_file_diff(self, filepath: str) -> str:
        ok, out = await self.run_git("diff", "HEAD", "--", filepath)
        if ok and out:
            return out
        full_path = Path(self.repo_path) / filepath
        if full_path.is_file():
            try:
                content = await asyncio.to_thread(
                    full_path.read_text, encoding="utf-8", errors="replace"
                )
                return f"[Untracked File: {filepath}]\n\n{content}"
            except Exception as e:
                return f"Could not read file: {e}"
        return "No diff available."

    async def toggle_stage(self, status_code: str, filepath: str) -> tuple[bool, str]:
        index_state = status_code[0]
        if index_state not in (" ", "?"):
            ok, out = await self.run_git("restore", "--staged", "--", filepath)
            return ok, f"Unstaged {filepath}" if ok else out
        ok, out = await self.run_git("add", "--", filepath)
        return ok, f"Staged {filepath}" if ok else out

    async def commit(self, message: str, amend: bool = False) -> tuple[bool, str]:
        if amend:
            return await self.run_git("commit", "--amend", "-m", message)
        return await self.run_git("commit", "-m", message)
