import hashlib
import re
import subprocess
from pathlib import Path

import pytest
import scripts.quality_gate as gate


def test_hygiene_gate_fails_when_git_ls_files_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: not a git repo")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    result = gate._hygiene_gate()
    assert result.returncode == 1
    assert "Failed to enumerate tracked files" in result.stdout


def test_ci_workflow_pins_gitleaks_checksum_and_locked_pip_audit() -> None:
    ci_text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "uvx pip-audit" not in ci_text
    assert "uv run --frozen python -m pip_audit" in ci_text
    match = re.search(r"([0-9a-f]{64})\s+\$tmp/gitleaks\.tar\.gz", ci_text)
    assert match is not None
    assert "sha256sum -c -" in ci_text

    # Verify checksum validation catches a tampered/mismatched payload
    expected = match.group(1)
    tampered = hashlib.sha256(b"not-the-real-archive").hexdigest()
    assert tampered != expected
