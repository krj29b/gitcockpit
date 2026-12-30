import hashlib
import json
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from gitcockpit.dist import (
    build_gh_release_upload_command,
    build_pypi_publish_command,
    clean_output_dir,
    collect_artifact_manifest,
    detect_dist_targets,
    detect_twine_check_command,
    format_artifact_manifest,
    format_size,
    is_version_tag,
    wheel_top_level_entries,
)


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


def test_artifact_manifest_and_wheel_entries(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    whl = dist_dir / "demo-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr("demo/__init__.py", "__version__ = '0.1.0'\n")
        zf.writestr("demo-0.1.0.dist-info/METADATA", "Name: demo\n")
    sdist = dist_dir / "demo-0.1.0.tar.gz"
    sdist.write_bytes(b"tarball-bytes")

    artifacts = collect_artifact_manifest(tmp_path, "dist")
    assert [a["name"] for a in artifacts] == [whl.name, sdist.name]
    assert artifacts[0]["wheel_entries"] == ["demo-0.1.0.dist-info/", "demo/"]
    assert artifacts[1]["sha256"] == hashlib.sha256(b"tarball-bytes").hexdigest()

    rendered = format_artifact_manifest(artifacts)
    assert "Artifact Manifest:" in rendered
    assert whl.name in rendered
    assert "wheel entries: demo-0.1.0.dist-info/, demo/" in rendered


def test_artifact_manifest_edge_cases(tmp_path: Path) -> None:
    assert format_artifact_manifest([]) == "Artifact Manifest: (no files found)"
    assert collect_artifact_manifest(tmp_path, "..") == []
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KiB"

    bad_whl = tmp_path / "corrupt.whl"
    bad_whl.write_bytes(b"not a zip")
    assert wheel_top_level_entries(bad_whl) == []


def test_detect_twine_check_command(tmp_path: Path) -> None:
    artifacts = [
        {"name": "demo-0.1.0-py3-none-any.whl", "path": str(tmp_path / "demo.whl")},
        {"name": "notes.txt", "path": str(tmp_path / "notes.txt")},
    ]
    with patch(
        "gitcockpit.dist.shutil.which",
        side_effect=lambda name: "/usr/bin/twine" if name == "twine" else None,
    ):
        assert detect_twine_check_command(artifacts) == [
            "twine",
            "check",
            str(tmp_path / "demo.whl"),
        ]
    with patch(
        "gitcockpit.dist.shutil.which",
        side_effect=lambda name: "/usr/bin/uvx" if name == "uvx" else None,
    ):
        assert detect_twine_check_command(artifacts) == [
            "uvx",
            "twine",
            "check",
            str(tmp_path / "demo.whl"),
        ]
    with patch("gitcockpit.dist.shutil.which", return_value=None):
        assert detect_twine_check_command(artifacts) is None
    assert detect_twine_check_command([{"name": "notes.txt", "path": "notes.txt"}]) is None


def test_is_version_tag() -> None:
    assert is_version_tag("v1.0.0") is True
    assert is_version_tag("v0.4.0-rc1") is True
    assert is_version_tag("v1") is True
    assert is_version_tag("release-1") is False
    assert is_version_tag("vanilla") is False


def test_release_commands(tmp_path: Path) -> None:
    artifacts = [
        {"name": "demo-0.1.0-py3-none-any.whl", "path": str(tmp_path / "demo.whl")},
        {"name": "demo-0.1.0.tar.gz", "path": str(tmp_path / "demo.tar.gz")},
    ]
    with patch("gitcockpit.dist.shutil.which", return_value="/usr/bin/tool"):
        assert build_gh_release_upload_command("v1.0.0", artifacts) == [
            "gh",
            "release",
            "upload",
            "v1.0.0",
            str(tmp_path / "demo.whl"),
            str(tmp_path / "demo.tar.gz"),
        ]
        assert build_pypi_publish_command(artifacts, dry_run=True) == [
            "uv",
            "publish",
            "--dry-run",
            str(tmp_path / "demo.whl"),
            str(tmp_path / "demo.tar.gz"),
        ]
        assert build_pypi_publish_command(artifacts, dry_run=False) == [
            "uv",
            "publish",
            str(tmp_path / "demo.whl"),
            str(tmp_path / "demo.tar.gz"),
        ]

    with patch("gitcockpit.dist.shutil.which", return_value=None):
        assert build_gh_release_upload_command("v1.0.0", artifacts) is None
        assert build_pypi_publish_command(artifacts) is None
    assert build_gh_release_upload_command("", artifacts) is None
