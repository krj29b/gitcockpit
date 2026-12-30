"""Dist artifact build backend detection and output directory helpers."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

from .tasks import MAX_MANIFEST_BYTES

_DIST_TARGETS_FILENAME = "dist_targets.json"
_MAKE_TARGET_RE = re.compile(r"^(dist|build)\s*:(?!=)", re.MULTILINE)
_JUST_RECIPE_RE = re.compile(r"^(dist|build)(?:\s+[^:=]*)?:", re.MULTILINE)


def _read_bounded(path: Path, max_bytes: int = MAX_MANIFEST_BYTES) -> str:
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    return raw.decode("utf-8", errors="replace")


def _parse_custom_target(entry: object) -> dict[str, object] | None:
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    cmd = entry.get("command")
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(cmd, list) or not cmd or not all(isinstance(p, str) and p for p in cmd):
        return None
    output_dir = entry.get("output_dir")
    return {
        "name": name.strip(),
        "command": list(cmd),
        "output_dir": output_dir.strip() if isinstance(output_dir, str) else "dist",
    }


def _load_custom_targets(root: Path, git_dir: Path | None) -> list[dict[str, object]]:
    config_dir = git_dir if git_dir is not None else root / ".git"
    cfg_path = config_dir / _DIST_TARGETS_FILENAME
    if not config_dir.is_dir() or not cfg_path.is_file():
        return []
    try:
        data = json.loads(_read_bounded(cfg_path))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [parsed for item in data if (parsed := _parse_custom_target(item)) is not None]


def _pyproject_targets(root: Path) -> list[dict[str, object]]:
    if not (root / "pyproject.toml").is_file():
        return []
    if shutil.which("uv") is not None:
        return [{"name": "uv build", "command": ["uv", "build", "--clear"], "output_dir": "dist"}]
    return [
        {
            "name": "python -m build",
            "command": [sys.executable, "-m", "build"],
            "output_dir": "dist",
        }
    ]


def _justfile_targets(root: Path) -> list[dict[str, object]]:
    if shutil.which("just") is None:
        return []
    for filename in ("justfile", "Justfile", ".justfile"):
        path = root / filename
        if not path.is_file():
            continue
        try:
            text = _read_bounded(path)
        except OSError:
            return []
        recipes = set(_JUST_RECIPE_RE.findall(text))
        for recipe in ("dist", "build"):
            if recipe in recipes:
                return [
                    {
                        "name": f"just {recipe}",
                        "command": ["just", recipe],
                        "output_dir": "dist",
                    }
                ]
    return []


def _makefile_targets(root: Path) -> list[dict[str, object]]:
    if shutil.which("make") is None:
        return []
    for filename in ("Makefile", "makefile", "GNUmakefile"):
        path = root / filename
        if not path.is_file():
            continue
        try:
            text = _read_bounded(path)
        except OSError:
            return []
        targets = set(_MAKE_TARGET_RE.findall(text))
        for target in ("dist", "build"):
            if target in targets:
                return [
                    {
                        "name": f"make {target}",
                        "command": ["make", target],
                        "output_dir": "dist",
                    }
                ]
    return []


def _cargo_targets(root: Path) -> list[dict[str, object]]:
    if (root / "Cargo.toml").is_file() and shutil.which("cargo") is not None:
        return [
            {
                "name": "cargo build --release",
                "command": ["cargo", "build", "--release"],
                "output_dir": "target/release",
            }
        ]
    return []


def _npm_targets(root: Path) -> list[dict[str, object]]:
    pkg = root / "package.json"
    if not pkg.is_file() or shutil.which("npm") is None:
        return []
    try:
        data = json.loads(_read_bounded(pkg))
    except (OSError, json.JSONDecodeError):
        return []
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if isinstance(scripts, dict) and isinstance(scripts.get("build"), str):
        return [{"name": "npm run build", "command": ["npm", "run", "build"], "output_dir": "dist"}]
    return []


def detect_dist_targets(
    repo_path: str | Path,
    git_dir: Path | None = None,
) -> list[dict[str, object]]:
    """Return prioritized runnable dist build profiles for `repo_path`."""
    root = Path(repo_path)
    if not root.is_dir():
        return []
    targets: list[dict[str, object]] = []
    targets.extend(_load_custom_targets(root, git_dir))
    for detector in (
        _pyproject_targets,
        _justfile_targets,
        _makefile_targets,
        _cargo_targets,
        _npm_targets,
    ):
        targets.extend(detector(root))
    return targets


def clean_output_dir(repo_path: str | Path, output_dir: str) -> None:
    """Safely remove contents of `output_dir` inside `repo_path`."""
    cleaned = output_dir.strip()
    if not cleaned:
        return
    root = Path(repo_path).resolve()
    target = (root / cleaned).resolve()
    if target == root or root not in target.parents:
        raise ValueError(f"Refusing to clean output directory outside repository: {output_dir}")
    if not target.exists():
        return
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)
