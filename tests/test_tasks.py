import asyncio
import shutil
import sys
from pathlib import Path

import pytest

from gitcockpit.tasks import (
    detect_check_command,
    detect_tasks,
    detect_tasks_with_errors,
    draft_commit_message,
    format_command,
    resolve_llm_command,
)


def test_detect_tasks_all_sources(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text(".PHONY: test\ntest:\n\tpytest\n", encoding="utf-8")
    (tmp_path / "justfile").write_text("_priv:\n\techo x\nlint:\n\truff check\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts": {"build": "vite"}}', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project.scripts]\ncli = "pkg:main"\n[tool.ruff]\nline-length = 100\n',
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()

    tasks = detect_tasks(tmp_path)
    names = [(t["source"], t["name"]) for t in tasks]
    assert ("Makefile", "test") in names
    assert ("justfile", "lint") in names
    assert ("justfile", "_priv") not in names
    assert ("package.json", "build") in names
    assert ("pyproject.toml", "cli") in names
    assert ("pyproject.toml", "pytest") in names
    assert ("pyproject.toml", "ruff check") in names


def test_detect_tasks_handles_invalid_files_and_isolates_errors(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("build:\n\techo ok\n", encoding="utf-8")
    (tmp_path / "package.json").write_text("[]", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("bad = [", encoding="utf-8")

    tasks, warnings = detect_tasks_with_errors(tmp_path)
    assert [(t["source"], t["name"]) for t in tasks] == [("Makefile", "build")]
    assert len(warnings) == 2
    assert any("package.json" in w for w in warnings)
    assert any("pyproject.toml" in w for w in warnings)

    (tmp_path / "package.json").write_text('{"scripts": 123}', encoding="utf-8")
    tasks2, warnings2 = detect_tasks_with_errors(tmp_path)
    assert [(t["source"], t["name"]) for t in tasks2] == [("Makefile", "build")]
    assert any("package.json" in w for w in warnings2)


def test_detect_check_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/bin/{cmd}")
    assert detect_check_command(tmp_path) is None

    (tmp_path / "tests").mkdir()
    assert detect_check_command(tmp_path) == ["pytest", "-q"]

    (tmp_path / "ruff.toml").write_text("", encoding="utf-8")
    assert detect_check_command(tmp_path) == ["ruff", "check", "."]

    (tmp_path / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    assert detect_check_command(tmp_path) == ["pre-commit", "run"]


def test_resolve_llm_and_draft_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_BROWSER_LLM_CMD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    assert resolve_llm_command() is None

    monkeypatch.setenv(
        "GIT_BROWSER_LLM_CMD",
        f'"{sys.executable}" -c "import sys; sys.stdin.read(); print(\'feat: drafted\')"',
    )
    cmd = resolve_llm_command()
    assert cmd is not None
    assert "python" in format_command(cmd).lower()

    async def scenario() -> None:
        ok, msg = await draft_commit_message("", cmd, str(tmp_path))
        assert not ok
        ok, msg = await draft_commit_message("+hello", cmd, str(tmp_path))
        assert ok
        assert msg == "feat: drafted"
        ok_missing, err_missing = await draft_commit_message(
            "+hello", ["definitely-missing-llm-bin-xyz"], str(tmp_path)
        )
        assert not ok_missing
        assert "not found" in err_missing

    asyncio.run(scenario())


def test_ai_drains_both_pipes(tmp_path: Path) -> None:
    async def scenario() -> None:
        script = "import sys; sys.stdin.read(); sys.stderr.write('e'*2000000); "
        async with asyncio.timeout(15):
            ok, text = await draft_commit_message(
                "+diff", [sys.executable, "-c", script + "print('short')"], str(tmp_path)
            )
            assert ok and text == "short"
            ok, text = await draft_commit_message(
                "+diff", [sys.executable, "-c", script + "print('x'*2000000)"], str(tmp_path)
            )
            assert not ok and "output limit" in text

    asyncio.run(scenario())
