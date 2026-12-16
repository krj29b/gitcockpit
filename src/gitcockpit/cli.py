import argparse

from .app import GitRepoBrowserApp


def main() -> None:
    parser = argparse.ArgumentParser(description="Terminal cockpit for your git repository")
    parser.add_argument("repo", nargs="?", default=".", help="Path to Git repository")
    parser.add_argument("--no-issues", action="store_true", help="Hide the Issue Tracker tab")
    parser.add_argument("--limit", type=int, default=100, help="Max commits to load")
    args = parser.parse_args()

    app = GitRepoBrowserApp(
        repo_path=args.repo,
        enable_issues=not args.no_issues,
        commit_limit=args.limit,
    )
    app.run()
