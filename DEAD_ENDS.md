# DEAD_ENDS.md

Approaches that were tried or considered and rejected. Check here before repeating work.
Add new entries at the top.

## Entry template
```
### <short title>  (YYYY-MM-DD)
- **Tried:** what was attempted
- **Result:** what happened / why it failed
- **Decision:** what to do instead
```

---

### Using a single event-loop turn after a toolbar action  (2026-12-19)
- **Tried:** used a zero-delay pilot pause before checking worker groups.
- **Result:** the stash apply test sometimes inspected status before the button handler started its worker.
- **Decision:** flush screen messages and wait for the expected status change after applying a stash.

### Relying on taskkill alone for the gate watchdog  (2026-12-19)
- **Tried:** used taskkill with the process tree option on a simulated blocked test.
- **Result:** the child process could still hold its port after the parent exited under restricted Windows permissions.
- **Decision:** use a Windows Job Object to own descendants where available. Exercise cleanup with a separate child and verify that it releases its port.

### Ending a UI test as soon as refresh returns  (2026-12-19)
- **Tried:** finished headless tests after refreshed data was visible and removed the fixed waits between modal submissions.
- **Result:** the watchdog caught stalls during asyncio shutdown in both staging and locked-save tests. A refresh can still queue preview work. Textual also ignores repeat clicks while a button has its active class.
- **Decision:** flush screen messages and wait for finite detail workers before teardown. For repeated submissions, wait for the button to accept input again. Check the specific refreshed state after a modal callback.

### Running non-repository tests under the checkout  (2026-12-18)
- **Tried:** pointed pytest's `--basetemp` at a fresh directory under `build/`.
- **Result:** Git and `LocalIssueStore` both found the parent checkout. The two tests expecting a non-repository failed there and passed in a temporary directory outside the checkout.
- **Decision:** keep non-repository fixtures outside any Git working tree. Use a fresh, dedicated directory for any explicit `--basetemp`.

### Waiting for every Textual worker in headless tests  (2026-12-18)
- **Tried:** used `app.workers.wait_for_complete()` after confirming a rebase or issue migration.
- **Result:** the directory tree's loader stays active for the lifetime of the app, so the test never completed.
- **Decision:** wait for the specific change in the refreshed data with a timeout, or await a single worker.

### Windows tool launchers in an existing virtual environment  (2026-12-18)
- **Tried:** ran the quality gate with the existing editable install and the original `uv run pyright` and `uv run radon` steps.
- **Result:** both launchers reported `uv trampoline failed to canonicalize script path`. A fresh temporary uv project environment passed both checks.
- **Decision:** when diagnosing this launcher error, use a fresh `UV_PROJECT_ENVIRONMENT` to verify the locked tools without replacing the developer's environment.

### Python 3.10 support with the strict gate  (2026-12-16)
- **Tried:** `requires-python >=3.10` plus `unref` in the dev group.
- **Result:** `uv lock` fails: `unref>=0.5.1` needs Python >= 3.11.
- **Decision:** require Python >= 3.12 (same as agent-dlp-proxy / adb-debloat-wizard).

### `.strip()` on git stdout corrupts `git status --porcelain`  (2026-12-16)
- **Tried:** original `run_git` returned `stdout.strip()`.
- **Result:** the leading space of the first porcelain line (` M a.txt`) was dropped, so the first file path became `.txt` and its state was misread. Found by `tests/test_git.py`.
- **Decision:** `run_git` uses `rstrip()` only; never strip leading whitespace of git output.

### Hidden search `Input` steals initial focus  (2026-12-16)
- **Tried:** relying on default Textual auto-focus.
- **Result:** the `display: none` `#search-input` got focus on startup, so `/` and every hotkey were typed into it.
- **Decision:** `AUTO_FOCUS = "#commits-table"` on the app. Keep it.

### Windows PowerShell 5.1 `Set-Content -Encoding utf8`  (2026-12-16)
- **Tried:** writing `pyproject.toml` with `Set-Content -Encoding utf8`.
- **Result:** adds a UTF-8 BOM; hatchling/tomllib fails with "Invalid statement (line 1, column 1)".
- **Decision:** write files with `[IO.File]::WriteAllText(..., UTF8Encoding($false))` or the editor tools.

### Names `gitdeck`, `gitpane`, `gitscope`, `gitdash`, `branchboard`  (2026-12-16)
- **Tried:** checking these as project/PyPI names.
- **Result:** taken on PyPI (gitscope, gitpane, gitloom, githarbor, branchboard) or crowded on GitHub (gitdeck, gitdash, repolens).
- **Decision:** use `gitcockpit` (free on PyPI; one dormant Swift repo `Ludvig-Hedin/GitCockpit` on GitHub).

### Single-file script distribution  (2026-12-16)
- **Tried:** `git-panel.py` with uv inline dependency header (~1040 lines).
- **Result:** works for `uv run`, but not installable from PyPI and hard to maintain.
- **Decision:** split into `src/gitcockpit/` package; old script kept in `.spec/legacy/git-panel.py.bak`.
