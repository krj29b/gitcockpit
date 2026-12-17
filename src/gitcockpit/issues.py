"""JSON-backed local issue store."""

import json
from pathlib import Path


class LocalIssueStore:
    """JSON-backed local issue tracker stored in .git/local_issues.json."""

    def __init__(self, repo_path: str) -> None:
        git_dir = Path(repo_path) / ".git"
        self.store_path = (git_dir if git_dir.is_dir() else Path(repo_path)) / "local_issues.json"

    def load(self) -> list[dict]:
        if not self.store_path.exists():
            return []
        try:
            return json.loads(self.store_path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def save(self, issues: list[dict]) -> None:
        self.store_path.write_text(json.dumps(issues, indent=2), encoding="utf-8")

    def add_issue(self, title: str, body: str, label: str = "task") -> dict:
        issues = self.load()
        next_id = max([i["id"] for i in issues], default=0) + 1
        issue = {
            "id": next_id,
            "title": title,
            "body": body,
            "label": label,
            "status": "open",
            "source": "local",
        }
        issues.append(issue)
        self.save(issues)
        return issue

    def toggle_status(self, issue_id: int) -> None:
        issues = self.load()
        for issue in issues:
            if issue["id"] == issue_id:
                issue["status"] = "closed" if issue["status"] == "open" else "open"
                break
        self.save(issues)

    def update_issue(self, issue_id: int, title: str, body: str, label: str = "task") -> bool:
        issues = self.load()
        for issue in issues:
            if issue["id"] == issue_id:
                issue["title"] = title
                issue["body"] = body
                issue["label"] = label
                self.save(issues)
                return True
        return False

    def delete_issue(self, issue_id: int) -> bool:
        issues = self.load()
        remaining = [i for i in issues if i["id"] != issue_id]
        if len(remaining) == len(issues):
            return False
        self.save(remaining)
        return True
