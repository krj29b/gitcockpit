import runpy
import sys
from pathlib import Path

import pytest

from gitcockpit import __version__, cli as cli_module


def test_version_is_semver_like() -> None:
    assert __version__.count(".") == 2


def test_main_parses_args_and_runs_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    class FakeApp:
        def __init__(
            self,
            repo_path: str,
            enable_issues: bool,
            commit_limit: int,
            *,
            watch_interval: float = 0.0,
        ) -> None:
            captured.update(
                repo=repo_path,
                issues=enable_issues,
                limit=commit_limit,
                watch_interval=watch_interval,
            )

        def run(self) -> None:
            captured["ran"] = True

    monkeypatch.setattr(cli_module, "GitRepoBrowserApp", FakeApp)
    monkeypatch.setattr(
        sys,
        "argv",
        ["gitcockpit", str(tmp_path), "--no-issues", "--limit", "7", "--watch-interval", "2.5"],
    )
    cli_module.main()
    assert captured == {
        "repo": str(tmp_path),
        "issues": False,
        "limit": 7,
        "watch_interval": 2.5,
        "ran": True,
    }


def test_python_m_entrypoint_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[bool] = []
    monkeypatch.setattr(cli_module, "main", lambda: called.append(True))
    runpy.run_module("gitcockpit", run_name="__main__")
    assert called == [True]
