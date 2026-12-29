# AGENTS.md

Guidance for AI agents and contributors working on this repo.

## Project
**gitcockpit**: a terminal UI (Textual) for browsing and operating on a git repository: commits, status/staging, branches, file tree, and local + GitHub issues. Python >= 3.10.

## Layout
```
src/gitcockpit/
  __init__.py   version (single source of truth, read by hatch)
  __main__.py   `python -m gitcockpit`
  cli.py        argparse + main()
  app.py        GitRepoBrowserApp (Textual App, bindings, workers, rendering)
  git.py        AsyncGitHelper: async wrapper over the `git` CLI
  issues.py     LocalIssueStore: JSON store at .git/local_issues.json
  modals.py     ModalScreens: new/delete branch, commit, new issue
  widgets.py    Toolbar: button row that wraps to the available width
tests/          pytest suite (real temp git repos + Textual pilot)
scripts/quality_gate.py  strict quality gate runner
.github/        CI (quality gate matrix, pip-audit, gitleaks) + dependabot
pyproject.toml  hatchling build; console script `gitcockpit`; all tool config
.spec/          plans (plan-00x-*.md) and legacy backup of the old single-file script
```

## Dev setup
```
uv sync --group dev
uv run gitcockpit [repo] [--no-issues] [--limit N]
```
Python >= 3.12 (matches the other repos; `unref` requires 3.11+).
Headless smoke test:
```python
async with GitRepoBrowserApp(".").run_test() as pilot:
    await pilot.pause(1)
```

## Conventions
- All git calls go through `AsyncGitHelper.run_git`; never block the event loop (use `asyncio.to_thread` for file IO).
- Long operations run as Textual `@work` workers; use `exclusive=True` with a `group` where results can race.
- UI logic stays in `app.py`/`modals.py`; `git.py` and `issues.py` must not import Textual.
- Each modal owns its CSS via the `CSS` class attribute and extends `CancellableModal`, so `Esc` cancels it.
- Add tab-specific actions to `TAB_ACTIONS` in `app.py`, so the footer shows them only where they work.
- Version lives only in `src/gitcockpit/__init__.py`.
- Keep dependencies minimal (`textual`, `rich`). Shell out to `git` / `gh` rather than adding libraries.

## Quality gate
Before finishing any change, `uv run python scripts/quality_gate.py` must exit `0`. It runs concurrently:
- **Ruff format** + **Ruff lint** (`E,W,F,I,B,C4,UP,ANN,SIM,PTH,RUF,ASYNC,S,PIE,C90,PLW1510`; McCabe <= 10), zero violations
- **Pyright** (`standard`, unnecessary `type: ignore` is an error)
- **Radon**: every function/class graded A or B
- **Unref**: no dead code
- **Hygiene**: no tracked secrets/backups/local data; `git.py` and `issues.py` must not import Textual/Rich; required docs exist
- then **pytest** (`-n 2`, two workers) with branch coverage, `fail_under = 80`

CI additionally runs `pip-audit` on locked runtime deps, `gitleaks`, a CLI smoke test, and `uv build` + `twine check --strict`.
Keep `uv.lock` committed and current (`uv lock`); CI uses `--frozen`.

### Test diagnostics

- Use `uv run python -m pytest -vv --durations=10 -o faulthandler_timeout=30 <nodeid>` for focused serial diagnosis. Run the full gate before finishing.
- Read `build/quality/<run>/progress*.jsonl` for each worker's last phase and `summary.txt` for timings. The gate dumps stacks at 30 seconds, terminates a stuck test at 45 seconds per active test, limits each static command to 120 seconds and limits pytest to 15 minutes.
- Use `_run_app` for headless scenarios and `wait_until` for the specific state change. Keep the directory loader out of completion checks. Each test gets an independent copy of the session Git fixture.

### Exception register
Record every suppression (tool, rule, scope, rationale) here in the same commit that adds it.

| Tool | Rule | Scope | Rationale |
|---|---|---|---|
| ruff | `RUF012` | `src/gitcockpit/app.py`, `modals.py` | Textual `BINDINGS`/`CSS` are class attributes by design. |
| ruff | `S101,S603,S607,ANN` | `tests/**` | Tests use asserts, call `git` directly, and skip annotations. |
| ruff | `S603,S607` | `scripts/quality_gate.py` | Runs fixed local tools without a shell. |
| ruff | `S603` | `src/gitcockpit/app.py` (`_open_in_editor`) | Launches `$VISUAL`/`$EDITOR` interactively inside `self.suspend()` without a shell. |
| unref | `used-names = on_*, action_*, btn_*, handle_*` | whole project | Textual dispatches handlers by naming convention. |

## Rules for agents
- Read `DEAD_ENDS.md` before trying an approach; add an entry when something fails or is rejected.
- Check `.spec/plans/` for existing plans before starting larger features.
- Do not publish to PyPI or push to remotes without explicit user approval.
- Make destructive git actions (delete branch, force) go through a confirmation modal.
- Verify changes with an editable install and a headless run before reporting done.
