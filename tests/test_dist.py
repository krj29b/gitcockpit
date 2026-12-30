import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gitcockpit.dist import clean_output_dir, detect_dist_targets


def test_detect_dist_targets_custom_and_backends(tmp_path: Path) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "dist_targets.json").write_text(
        json.dumps([{"name": "Custom", "command": ["echo", "ok"], "output_dir": "out"}]),
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "justfile").write_text("dist:\n\techo dist\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("build:\n\techo build\n", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text("[package]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite build"}}), encoding="utf-8"
    )

    with patch("gitcockpit.dist.shutil.which", return_value="/usr/bin/tool"):
        targets = detect_dist_targets(tmp_path, git_dir=git_dir)

    names = [t["name"] for t in targets]
    assert names == [
        "Custom",
        "uv build",
        "just dist",
        "make build",
        "cargo build --release",
        "npm run build",
    ]
    assert targets[0]["output_dir"] == "out"
    assert targets[1]["command"] == ["uv", "build", "--clear"]


def test_detect_dist_targets_fallbacks_and_malformed(tmp_path: Path) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "dist_targets.json").write_text("{corrupt", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text("{bad json", encoding="utf-8")

    with patch("gitcockpit.dist.shutil.which", return_value=None):
        targets = detect_dist_targets(tmp_path, git_dir=git_dir)

    assert len(targets) == 1
    assert targets[0]["name"] == "python -m build"
    assert targets[0]["command"] == [sys.executable, "-m", "build"]
    assert detect_dist_targets(tmp_path / "missing") == []


def test_clean_output_dir_and_traversal_guard(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    sub = dist_dir / "nested"
    sub.mkdir(parents=True)
    (dist_dir / "old.whl").write_text("old", encoding="utf-8")
    (sub / "file.txt").write_text("nested", encoding="utf-8")

    clean_output_dir(tmp_path, "dist")
    assert dist_dir.exists()
    assert list(dist_dir.iterdir()) == []

    # Missing directory and blank output_dir are no-ops.
    clean_output_dir(tmp_path, "nonexistent")
    clean_output_dir(tmp_path, "")

    with pytest.raises(ValueError, match="outside repository"):
        clean_output_dir(tmp_path, "..")
    with pytest.raises(ValueError, match="outside repository"):
        clean_output_dir(tmp_path, ".")
