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
pyproject.toml  hatchling build; console script `gitcockpit`
.spec/          plans (plan-00x-*.md) and legacy backup of the old single-file script
```

## Dev setup
```
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -e .
gitcockpit [repo] [--no-issues] [--limit N]
```
Headless smoke test:
```python
async with GitRepoBrowserApp(".").run_test() as pilot: await pilot.pause(1)
```

## Conventions
- All git calls go through `AsyncGitHelper.run_git`; never block the event loop (use `asyncio.to_thread` for file IO).
- Long operations run as Textual `@work` workers; use `exclusive=True` with a `group` where results can race.
- UI logic stays in `app.py`/`modals.py`; `git.py` and `issues.py` must not import Textual.
- Each modal owns its CSS via the `CSS` class attribute.
- Version lives only in `src/gitcockpit/__init__.py`.
- Keep dependencies minimal (`textual`, `rich`). Shell out to `git` / `gh` rather than adding libraries.

## Rules for agents
- Read `DEAD_ENDS.md` before trying an approach; add an entry when something fails or is rejected.
- Check `.spec/plans/` for existing plans before starting larger features.
- Do not publish to PyPI or push to remotes without explicit user approval.
- Make destructive git actions (delete branch, force) go through a confirmation modal.
- Verify changes with an editable install and a headless run before reporting done.
