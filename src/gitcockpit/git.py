"""Async wrapper around the git CLI."""

import asyncio
from pathlib import Path
from typing import Dict, List


class AsyncGitHelper:
    def __init__(self, repo_path: str = "."):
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
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode == 0:
                return True, stdout.decode("utf-8", errors="replace").strip()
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

    async def get_branches(self) -> List[Dict[str, str]]:
        ok, out = await self.run_git(
            "branch",
            "-a",
            "--format=%(HEAD)|%(refname:short)|%(objectname:short)|%(subject)",
        )
        branches = []
        if not ok or not out:
            return branches
        for line in out.splitlines():
            parts = line.split("|", 3)
            if len(parts) == 4:
                branches.append(
                    {
                        "current": parts[0].strip() == "*",
                        "name": parts[1].strip(),
                        "hash": parts[2].strip(),
                        "subject": parts[3].strip(),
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
        return await self.run_git("push")

    async def get_commits(self, limit: int = 100) -> List[Dict[str, str]]:
        ok, out = await self.run_git(
            "log",
            f"-n {limit}",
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

    async def get_status_files(self) -> List[Dict[str, str]]:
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

    async def commit(self, message: str) -> tuple[bool, str]:
        return await self.run_git("commit", "-m", message)
