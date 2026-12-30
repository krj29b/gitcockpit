import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

GIT_ENV_ARGS = [
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.com",
    "-c",
    "commit.gpgsign=false",
]


def run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *GIT_ENV_ARGS, "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture(scope="session")
def repo_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A real git repo with two commits and one modified + one untracked file."""
    path = tmp_path_factory.mktemp("template")
    run_git(path, "init", "-b", "main")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    run_git(path, "add", "a.txt")
    run_git(path, "commit", "-m", "first")
    (path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    run_git(path, "commit", "-am", "second")
    (path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (path / "new.txt").write_text("untracked\n", encoding="utf-8")
    return path


@pytest.fixture
def repo(repo_template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(repo_template, tmp_path / "demo")


@pytest.fixture(scope="session", autouse=True)
def git_identity():
    with pytest.MonkeyPatch.context() as monkeypatch:
        _isolate_git(monkeypatch)
        yield


@pytest.fixture(autouse=True)
def isolate_recent_repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITCOCKPIT_REPOS_FILE", str(tmp_path / "recent_repos.json"))


def _isolate_git(monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_") and key != "GIT_EXEC_PATH":
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for var, value in {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(var, value)


@pytest.fixture
def non_repo():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder).resolve()
        assert not any((d / ".git").exists() for d in (path, *path.parents))
        yield path


async def wait_until(description, predicate, *, state=None, seconds=10):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not (value := predicate()):
        if loop.time() >= deadline:
            tasks = [t.get_name() for t in asyncio.all_tasks()]
            pytest.fail(
                f"{description} timed out after {seconds}s, last={state() if state else value}, tasks={tasks}"
            )
        await asyncio.sleep(0.01)


def _progress(node, phase):
    import json
    import time

    destination = os.getenv("GITCOCKPIT_TEST_PROGRESS")
    if destination:
        dest = Path(destination)
        if worker := os.getenv("PYTEST_XDIST_WORKER"):
            dest = dest.with_name(f"{dest.stem}.{worker}{dest.suffix}")
        with dest.open("a", encoding="utf-8") as handle:
            print(json.dumps([time.monotonic(), node, phase]), file=handle)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node):
    """Runs in the xdist controller, also when a worker crashes mid-test."""
    _progress(node.gateway.id, "down")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _progress(item.nodeid, "setup")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item):
    _progress(item.nodeid, "call")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item):
    _progress(item.nodeid, "teardown")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    _progress(item.nodeid, "start")
    try:
        return (yield)
    finally:
        _progress(item.nodeid, "done")
