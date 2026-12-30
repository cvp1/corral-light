# AGENTS.md — Corral Light

A map for coding agents, not a manual. The README says what Corral Light is;
the code's docstrings and `docs/*-plan.md` say why each part is the way it is.
Read the module you are changing before you change it.

## What it is, in one breath

A stdlib-only Python hub (`hub.py`) serving a single-page wall (`static/`)
that runs ACP coding agents as panes, each held by a keeper process so a hub
restart does not end it. Python 3.9+, no third-party packages, no build step.

## Invariants (a change that breaks one is wrong, however green)

- **Stdlib only.** No pip dependencies in the hub or its tests.
- **`corral_core/` is shared** with full Corral: change it only when both
  need the change, and expect the whole suite to run.
- **`worktrees.py` is the only module that runs git.**
- **Tests never touch the live store.** Every test module calls
  `testkit.scratch.default_state()` before importing `sessions` or `hub`
  (STATE binds at import); `sessions.py` raises if it does not.
- **The browser is untrusted until paired**: every `/api/*` route sits behind
  the login check, and POSTs behind the same-origin check too.
- **A switched-off feature (`features.py`) is refused by route and hidden in
  the page** (`data-feat` in HTML, `featOn()` in JS). A new surface that
  belongs to a feature must do both.
- **No dead ends** (`dead_ends.py`): a message that tells someone to run a
  command has a button that does it, or a stated reason it cannot. A new kind
  of stop is a row in `stops.py`, with its next step.
- **Approvals bind to bytes**: a permission card's digest, a review's frozen
  tree. Never let an action approve something the operator was not shown.

## Where things live

| Area | Files |
|---|---|
| Server, routes, state document | `hub.py` |
| Panes, agents, permissions, worktree review | `sessions.py`, `corral_core/sessions.py`, `keeper.py` |
| Own-branch worktrees and their review | `worktrees.py`, `challenge.py`, `review_sandbox.py` |
| Test runs on the review card (badge only) | `testrunner.py`, `module_sandbox.py` (test profile, reaper), `docs/test-runner-plan.md` |
| Multi-vendor panels | `panel.py`, `panel_mcp.py` |
| Scheduled jobs | `schedule.py` (the CLI calls it `later`) |
| Feature switches | `features.py` |
| Other hubs | `hublink.py`, `drive*.py` |
| Push alerts and reminders | `webpush.py`, `notify.py`, `hub.py` (`remind_due`) |
| The wall | `static/index.html`, `static/app.js`, `static/style.css`, `static/sw.js` |
| Lanes (which agents can start) | `lanes.py`, `lane_probe.py`, `doctor.py` |
| Plans and reviews | `docs/*-plan.md`, `reviews/` |

## Commands

```sh
# The tests your change's dependencies select (import graph + named paths):
python3 tests/affected.py --why          # list them, with what pulled each in
python3 tests/affected.py --run          # and run them

# Or one module's tests by hand:
python3 -m unittest test_<module>

# The page's own self-tests (pure functions pulled out of app.js):
for f in selftest_*.mjs; do node "$f" >/dev/null || echo "FAIL $f"; done

# Structural checks that most UI and route changes trip:
python3 -m unittest test_browser_files \
  test_corral_light.EveryUiCallHasADefinition \
  test_corral_light.StructuralIndependence

# The full suite is CI's job (4 shards by measured duration), not yours:
python3 tests/ci_shard.py run 1 4
```

CI's macOS job runs on a pull request only if the change can reach what it
tests (`python3 tests/affected.py --mac` says which, and why); anything it
cannot account for runs it, and so does every push to master. A skipped macOS
job is a pass.

`test_corral_light.py` star-imports every other test module: running it
locally runs everything. Run only the modules your change's imports select.

## Definition of done

1. The behaviour you changed has a test, and at least one check that would
   **fail if the change were wrong** (a negative control, not just a pass).
2. The modules your change imports pass locally; `selftest_*.mjs` pass if you
   touched `static/`.
3. **No test was edited or deleted to make it pass.** If a test and the task
   disagree, stop and ask the operator. Under Review at the end, test edits
   go to the operator's card for exactly this reason.
4. CI is green on the pull request. A flaky job is rerun once and named in
   the PR; it is never the reason a real failure gets merged.

## CI traps (each has cost a CI round)

- **A new route** must be added to the allowlist in
  `test_corral_light.StructuralIndependence`.
- **A new test module** must be star-imported in `test_corral_light.py`;
  `EveryTestClassRunsInCI` fails the build until it is.
- **A selftest extracts functions from `app.js` by name** and runs them with
  only the globals its harness passes. A new helper called from an extracted
  function means updating that harness (`selftest_*.mjs`) too.
- **`EveryUiCallHasADefinition`** reads `word (` as a call: avoid it in
  user-facing strings (write `word: asks once`, not `word (asks once)`), and
  write `await fetch(u)` then `await r.text()`, not `await (await fetch(u)).text()`.
- **Do not test through `/api/state`** in a module that shares a CI shard:
  other classes replace the hub's manager. Unit-test the helper that builds
  the field instead (see `hub.feature_fields`).
- **Some selftests pin exact source lines** (e.g. the New dialog's close
  handler). Prefer moving logic to the hub over rewriting a pinned line.
