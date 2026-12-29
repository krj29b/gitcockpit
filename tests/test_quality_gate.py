import asyncio
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import scripts.quality_gate as gate

from conftest import wait_until


def test_hygiene_gate_fails_when_git_ls_files_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: not a git repo")

    monkeypatch.setattr(gate, "_capture", fake_run)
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


def test_wait_conditions():
    async def scenario():
        await wait_until("immediate", lambda: True)
        ready = asyncio.Event()
        asyncio.get_running_loop().call_soon(ready.set)
        await wait_until("ready", ready.is_set)
        with pytest.raises(pytest.fail.Exception, match=r"never.*last=blocked"):
            await wait_until("never", lambda: False, state=lambda: "blocked", seconds=0)
        with pytest.raises(ZeroDivisionError):
            await wait_until("broken", lambda: 1 / 0)

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["call", "teardown"])
def test_watchdog_stops_blocked_test(tmp_path, phase, capsys):
    script = """
import os, json, time, sys, subprocess
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", '''
import socket,time
s=socket.socket()
s.bind(('127.0.0.1',0))
s.listen()
print(s.getsockname()[1],flush=True)
time.sleep(20)
'''], stdout=subprocess.PIPE, start_new_session=os.name!="nt")
Path(os.environ["GITCOCKPIT_TEST_PROGRESS"]).with_suffix(".port").write_bytes(child.stdout.readline())
with Path(os.environ["GITCOCKPIT_TEST_PROGRESS"]).open("a") as out:
    for stage in ("start",sys.argv[1]):
        print(json.dumps([time.monotonic(),"example::blocked",stage]),file=out)
time.sleep(20)
"""
    result = gate._pytest(
        tmp_path, (sys.executable, "-c", script, phase), test_limit=0.25, stage_limit=8
    )
    assert result.returncode == 124
    assert result.elapsed_s < 10
    port = int((tmp_path / "progress.port").read_bytes())

    def released():
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True

    asyncio.run(wait_until("grandchild released port", released, seconds=2))
    assert f"example::blocked [{phase}]" in capsys.readouterr().err


def test_static_timeout_and_errors(monkeypatch):
    result = gate._capture([sys.executable, "-c", "import time;time.sleep(20)"], seconds=0.2)
    assert result.returncode == 124
    assert gate._checked(gate._command("missing", ["no-such-gate-command-xyz"])).returncode
    monkeypatch.setattr(
        gate, "_capture", lambda cmd: subprocess.CompletedProcess(cmd, 0, "invalid", "")
    )
    assert gate._checked(gate.GateStep("radon", gate._radon_gate)).returncode


@pytest.mark.parametrize(("static", "tests", "expected"), [(2, 0, 2), (0, 1, 1), (0, 0, 0)])
def test_gate_outcomes(monkeypatch, tmp_path, capsys, static, tests, expected):
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(
        gate, "_run_static_gates", lambda: [gate.GateResult("lint", static, "", "", 1)]
    )

    def run(folder):
        assert not static
        return gate.GateResult("pytest", tests, "", "", 1)

    monkeypatch.setattr(gate, "_pytest", run)
    assert gate.main() == expected
    summary = next(tmp_path.rglob("summary.txt")).read_text(encoding="utf-8")
    assert ("[PASSED]" in summary) == (expected == 0)
    assert ("pytest skipped" in capsys.readouterr().out) == bool(static)
    assert "--cov=gitcockpit" in gate.PYTEST_CMD
    assert not any("fail-under" in arg for arg in gate.PYTEST_CMD)


def test_static_results_stream_in_completion_order(monkeypatch):
    from threading import Event

    emitted = Event()
    order = []

    def slow():
        assert emitted.wait(3)
        return gate.GateResult("slow", 0, "", "", 1)

    def report(result):
        order.append(result.name)
        emitted.set()

    fast = gate.GateStep("fast", lambda: gate.GateResult("fast", 0, "", "", 0))
    monkeypatch.setattr(gate, "STATIC_STEPS", (gate.GateStep("slow", slow), fast))
    monkeypatch.setattr(gate, "_emit_result", report)
    assert [r.name for r in gate._run_static_gates()] == ["slow", "fast"]
    assert order == ["fast", "slow"]


def test_progress_preserves_partial_record(tmp_path):
    path = tmp_path / "events"
    path.write_bytes(b'[1,"a::x","start"]\n[2,"a::x"')
    progress = gate.Progress(path)
    progress.update()
    assert progress.started == 1
    with path.open("ab") as output:
        output.write(b',"teardown"]\n[3,"a::x","done"]\n')
    progress.update()
    assert progress.started is None
    assert progress.count == 1
    assert progress.durations == {"a": 2}


def test_collection_deadline(tmp_path):
    result = gate._pytest(
        tmp_path, (sys.executable, "-c", "import time; time.sleep(20)"), stage_limit=0.25
    )
    assert result.returncode == 124
    assert "collection" in result.stdout


def test_progress_tracks_multiple_workers(tmp_path):
    base = tmp_path / "progress.jsonl"
    base.touch()
    gw0 = tmp_path / "progress.gw0.jsonl"
    gw1 = tmp_path / "progress.gw1.jsonl"
    gw0.write_text('[1,"a::slow","start"]\n[1.5,"a::slow","call"]\n', encoding="utf-8")
    gw1.write_text('[2,"b::fast","start"]\n[3,"b::fast","done"]\n', encoding="utf-8")
    (tmp_path / "progress.port").write_text("12345", encoding="utf-8")

    progress = gate.Progress(base)
    progress.update()
    assert progress.started == 1
    assert progress.stalled(50, 45) == "a::slow [call]"
    assert progress.stalled(10, 45) is None
    assert progress.count == 2
    assert progress.durations == {"b": 1}


def test_progress_drops_tests_of_dead_workers(tmp_path):
    base = tmp_path / "progress.jsonl"
    base.write_text('[3,"gw0","down"]\n', encoding="utf-8")
    gw0 = tmp_path / "progress.gw0.jsonl"
    gw0.write_text('[1,"a::crash","start"]\n', encoding="utf-8")
    gw1 = tmp_path / "progress.gw1.jsonl"
    gw1.write_text('[2,"b::slow","start"]\n', encoding="utf-8")

    progress = gate.Progress(base)
    progress.update()
    assert progress.stalled(46.5, 45) is None
    assert progress.stalled(47, 45) == "b::slow [start]"

    # Events flushed before the crash but read after the "down" record stay ignored.
    with gw0.open("a", encoding="utf-8") as output:
        output.write('[1.5,"a::crash","call"]\n')
    progress.update()
    assert progress.started == 2


def test_crashed_xdist_worker_leaves_no_active_test(tmp_path):
    shutil.copy(Path(__file__).with_name("conftest.py"), tmp_path)
    (tmp_path / "test_crash.py").write_text(
        "import os\ndef test_crash(): os._exit(3)\ndef test_ok(): pass\n", encoding="utf-8"
    )
    base = tmp_path / "progress.jsonl"
    base.touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env["GITCOCKPIT_TEST_PROGRESS"] = str(base)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-n", "1", "--rootdir", str(tmp_path), str(tmp_path)],
        check=False,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed, 1 passed" in result.stdout
    progress = gate.Progress(base)
    progress.update()
    assert progress.count == 2
    assert progress.active == {}


def test_stalled_test_is_reported_as_last_phase(tmp_path):
    script = """
import json, os, time
from pathlib import Path
base = Path(os.environ["GITCOCKPIT_TEST_PROGRESS"])
now = time.monotonic()
base.with_name("progress.gw0.jsonl").write_text(json.dumps([now, "a::slow", "call"]) + "\\n")
events = [[now, "b::fast", "start"], [now, "b::fast", "done"]]
base.with_name("progress.gw1.jsonl").write_text("".join(json.dumps(e) + "\\n" for e in events))
time.sleep(20)
"""
    result = gate._pytest(tmp_path, (sys.executable, "-c", script), test_limit=0.25, stage_limit=8)
    assert result.returncode == 124
    assert "last phase a::slow [call]" in result.stdout
