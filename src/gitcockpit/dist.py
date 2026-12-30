"""Dist artifact build backend detection and output directory helpers."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from .tasks import MAX_MANIFEST_BYTES

_DIST_TARGETS_FILENAME = "dist_targets.json"
_MAKE_TARGET_RE = re.compile(r"^(dist|build)\s*:(?!=)", re.MULTILINE)
_JUST_RECIPE_RE = re.compile(r"^(dist|build)(?:\s+[^:=]*)?:", re.MULTILINE)
_VERSION_TAG_RE = re.compile(r"^v\d+")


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


def format_size(num_bytes: int) -> str:
    """Format a byte count as a compact human-readable size."""
    size = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024.0 or unit == "GiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def sha256_file(path: Path) -> str:
    """Compute the hex SHA-256 digest of a file in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65_536):
            digest.update(chunk)
    return digest.hexdigest()


def wheel_top_level_entries(path: Path) -> list[str]:
    """Return sorted unique top-level archive entries for a `.whl` file."""
    try:
        with zipfile.ZipFile(path) as archive:
            top = {
                f"{name.split('/', 1)[0]}/" if "/" in name else name
                for name in archive.namelist()
                if name
            }
            return sorted(top)
    except (OSError, zipfile.BadZipFile):
        return []


def collect_artifact_manifest(
    repo_path: str | Path,
    output_dir: str,
) -> list[dict[str, object]]:
    """Scan `output_dir` inside `repo_path` and collect sizes, SHA-256, and wheel contents."""
    cleaned = output_dir.strip()
    if not cleaned:
        return []
    root = Path(repo_path).resolve()
    target = (root / cleaned).resolve()
    if target == root or root not in target.parents or not target.is_dir():
        return []
    files = sorted((p for p in target.iterdir() if p.is_file()), key=lambda p: p.name)
    artifacts: list[dict[str, object]] = []
    for path in files:
        size = path.stat().st_size
        artifacts.append(
            {
                "name": path.name,
                "path": str(path),
                "size": size,
                "size_human": format_size(size),
                "sha256": sha256_file(path),
                "wheel_entries": wheel_top_level_entries(path) if path.suffix == ".whl" else [],
            }
        )
    return artifacts


def format_artifact_manifest(artifacts: list[dict[str, object]]) -> str:
    """Format built artifacts as a readable table with SHA-256 checksums and wheel entries."""
    if not artifacts:
        return "Artifact Manifest: (no files found)"
    name_w = max(len("Filename"), *(len(str(a["name"])) for a in artifacts))
    size_w = max(len("Size"), *(len(str(a["size_human"])) for a in artifacts))
    lines = [
        "Artifact Manifest:",
        f"  {'Filename':<{name_w}}  {'Size':>{size_w}}  SHA-256",
        f"  {'-' * name_w}  {'-' * size_w}  {'-' * 64}",
    ]
    for item in artifacts:
        lines.append(
            f"  {item['name']!s:<{name_w}}  {item['size_human']!s:>{size_w}}  {item['sha256']}"
        )
        entries = item.get("wheel_entries")
        if isinstance(entries, list) and entries:
            lines.append(f"    wheel entries: {', '.join(str(e) for e in entries)}")
    return "\n".join(lines)


def detect_twine_check_command(artifacts: Sequence[Mapping[str, object]]) -> list[str] | None:
    """Build a `twine check` or `uvx twine check` command for built Python distributions."""
    dist_paths = [
        str(a["path"]) for a in artifacts if str(a["name"]).endswith((".whl", ".tar.gz", ".zip"))
    ]
    if not dist_paths:
        return None
    if shutil.which("twine") is not None:
        return ["twine", "check", *dist_paths]
    if shutil.which("uvx") is not None:
        return ["uvx", "twine", "check", *dist_paths]
    return None


def is_version_tag(tag_name: str) -> bool:
    """Return True when `tag_name` looks like a version release tag (e.g. `v1.0.0`, `v1`)."""
    return bool(_VERSION_TAG_RE.match(tag_name.strip()))


def build_gh_release_upload_command(
    tag: str,
    artifacts: Sequence[Mapping[str, object]],
) -> list[str] | None:
    """Build a `gh release upload <tag> <files...>` command if `gh` and artifacts exist."""
    cleaned_tag = tag.strip()
    paths = [str(a["path"]) for a in artifacts if a.get("path")]
    if not cleaned_tag or not paths or shutil.which("gh") is None:
        return None
    return ["gh", "release", "upload", cleaned_tag, *paths]


def build_pypi_publish_command(
    artifacts: Sequence[Mapping[str, object]],
    *,
    dry_run: bool = True,
) -> list[str] | None:
    """Build a `uv publish [--dry-run] <files...>` command for Python distributions."""
    dist_paths = [
        str(a["path"])
        for a in artifacts
        if str(a.get("name", "")).endswith((".whl", ".tar.gz", ".zip")) and a.get("path")
    ]
    if not dist_paths or shutil.which("uv") is None:
        return None
    cmd = ["uv", "publish"]
    if dry_run:
        cmd.append("--dry-run")
    cmd.extend(dist_paths)
    return cmd
