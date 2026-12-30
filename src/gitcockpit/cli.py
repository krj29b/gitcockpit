import argparse

from .app import GitRepoBrowserApp


def main() -> None:
    parser = argparse.ArgumentParser(description="Terminal cockpit for your git repository")
    parser.add_argument("repo", nargs="?", default=".", help="Path to Git repository")
    parser.add_argument("--no-issues", action="store_true", help="Hide the Issue Tracker tab")
    parser.add_argument("--limit", type=int, default=100, help="Max commits to load")
    parser.add_argument(
        "--watch-interval",
        type=float,
        default=5.0,
        help="Seconds between working-tree status polls (0 to disable)",
    )
    args = parser.parse_args()

    app = GitRepoBrowserApp(
        repo_path=args.repo,
        enable_issues=not args.no_issues,
        commit_limit=args.limit,
        watch_interval=max(0.0, args.watch_interval),
    )
    app.run()
