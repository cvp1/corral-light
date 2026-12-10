# Test runner on the review card — plan

Status: v1 BUILT, 2026-12-10, macOS on Apple silicon only; "What shipped" in §7
says exactly what is and is not in it. Plan v1 is from 2026-10-16. The
operator decided §6 on 2026-12-09 (all three as written; the badge never
blocks). Phase 0 on macOS: F1, F1b, F2, F4, F5 and F8 pass (F4 with two
named exceptions); F3, F6 and F7 are unit tests in `test_testrunner.py`.
Reviewed in one round by a
three-vendor panel (Codex, Grok, Gemini). The charge and the three answers
are in `reviews/2026-10-16-test-runner-panel/`. All three said "build with
changes". This version folds those changes in. §6 lists the decisions the
operator must make before Phase 0 starts.

**What this adds.** When an agent's branch reaches a review card, the
operator can run the repository's test command against the exact frozen tree
the card shows. The card gets a badge for that tree: passed, failed, timed
out, or one of the states that say why there is no result.

**What it is not.** A green badge means "the operator's command exited 0 on
this tree in the sandbox". It does not mean the change is safe. A hostile
test suite can exit 0 on purpose. The badge never blocks merge or push.

**Where it came from.** An outside feature spec (Epic 1) proposed
auto-detecting a runner, reading `.corral.json` from the worktree, and
running `eval "$TEST_CMD"` in the worktree. That puts code the agent wrote
in charge of what runs on the operator's machine, outside any sandbox, with
the operator's keys. This plan keeps the goal and drops that mechanism.

## 1. The rule above all others

The sandbox is the security boundary, not the command. The operator picks
`pytest`, but pytest imports the agent's `conftest.py`. The operator picks
`npm test`, but npm runs the agent's `package.json` script. Every design
choice below assumes the code under test is hostile. When the sandbox is
unavailable, nothing runs. There is no unsandboxed fallback.

## 2. Design

**D1. Where the command comes from.** Only the hub's own config, per
registered repository (keyed by the repository's path on the hub, never by a
remote URL the agent can edit). It is an argv list, never a shell string.
`argv[0]` must be an absolute path outside the scratch dir; a relative
`argv[0]` such as `./gradlew` is refused. The hub sets `PATH`, and it never
includes the scratch dir. Nothing in the agent's tree is read to choose or
change the command. Detection may later suggest a command in the UI, which
the operator confirms into config; detection never runs anything.

**D2. The sandbox.** A new **test profile** in `module_sandbox.py`, separate
from the collector profile. It shares `available()` and `build_argv()`.

- Linux: the existing bubblewrap allowlist (empty root, no network, own pid
  namespace, die-with-parent, cleared env). Children are fine there: the pid
  namespace ends them all. Add a size-capped tmpfs or a quota for scratch.
- macOS: the collector profile denies `process-fork` on purpose, because a
  `setsid()` child escapes the process group and macOS has no pid namespace
  to end it. Test runners fork, so the test profile must allow it. That is
  safe only with a proven reaping method. Phase 0 decides between three
  candidates: polling the run's descendants and killing them by pid; a
  dedicated unprivileged user whose processes are all killed by uid; or a
  throwaway VM. Until one passes falsifier F1, macOS reports the sandbox as
  unavailable for tests.
- Both: `TMPDIR` and `HOME` are inside scratch. A minimal `mach-lookup`
  allowlist on macOS. `RLIMIT_AS` is dropped from the test profile, because
  V8, Go and the JVM reserve far more address space than they use. Memory
  is bounded by cgroups on Linux where available; on macOS it is bounded
  only by concurrency 1 and the wall-clock limit, and the plan says so.
  `RLIMIT_CPU` and `RLIMIT_FSIZE` stay.

**D3. Dependencies.** No network during a test run. Real suites need
installed dependencies, which are gitignored and absent from the frozen
tree. Two sources only:

- Operator-declared read-only toolchain prefixes, such as the Homebrew
  prefix or a Python install. Each path is canonicalised. A path under
  `$HOME` is refused unless the operator names it, and the known secret
  locations stay refused even then. `~/.cargo` holds a registry token in
  `credentials.toml`, so a home cache is never bound whole.
- A per-repository dependency dir the hub builds itself, keyed by the
  digest of the lockfile in the frozen tree. The build is a separate,
  operator-started step that runs in its own sandbox with install scripts
  off (`npm ci --ignore-scripts` and the like) and registry access only.
  The test run mounts the result read-only, or clones it into scratch with
  APFS copy-on-write.

The agent's own `node_modules` or `.venv` is never used. A missing
dependency dir yields **error: dependencies not built**, never **failed**.

**D4. The tree under test.** Reuse `sessions._challenge_export`: it streams
`git archive` of the frozen tree, drops members that escape the dir through
`tarfile.data_filter`, and refuses trees over the size cap. No
`git worktree add` and no `checkout-index`, since both can run filters or
expose `.git`. Known gaps, stated on the badge: submodules and LFS content
are not present, and `export-ignore` in the tree's own `.gitattributes`
leaves files out. When that attribute appears in the diff, the card says so.

**D5. What a result is bound to.** The key is (repository, tree oid,
command digest, dependency digest, sandbox-profile version). A change to any
part makes the badge **stale**. Two worktrees with the same tree and the
same key share one result. The result tests the branch as committed, not
merged with the current base; the badge says that in words. A trial merge
with `git merge-tree` is out of v1.

**D6. When it runs.** v1: the operator presses **Run tests** on the card.
No automatic run. One active attempt per key; global concurrency 1; a
per-pane queue cap; a hard ceiling on the operator's timeout (default 180s,
cap 600s). A per-repository opt-in for automatic runs can follow once v1
has been used for real.

**D7. Output and the log.** The hub reads only the run's stdout and stderr
pipes. It never reads anything the run wrote into scratch, so there is no
junit or coverage read-back in v1. The log keeps the first 64 KiB and the
last 192 KiB with a truncation marker, stored in hub state, never in the
tree. The wall renders it as plain text through `textContent`. The ANSI
colour viewer is cut from v1. On timeout, the hub closes its pipe ends after
the kill, so a surviving child holding the pipe cannot hang the reader.

**D8. States.** `unconfigured`, `unavailable` (the sandbox cannot run
here), `queued`, `running`, `passed` (shown as "command exited 0"),
`failed`, `timed_out`, `error` (export, dependency or sandbox setup failed),
and `stale`. Unconfigured and unavailable must not look like a pass or a
fail. Each attempt is kept, so a re-run that passes does not erase an
earlier failure; the card shows "passed on retry 2".

**D9. Lifecycle.** A hub restart turns every `running` attempt into `error`.
Scratch is deleted only after every process of the run is gone, with the
existing walk-chmod-rmtree that does not follow links. Results and logs
expire with the card.

## 3. Phase 0: falsifiers

Each is a test that can fail. If one fails, that part of the design stops.

| ID | Test | Fails when |
|---|---|---|
| F1 | A test that calls `setsid()` and forks an endless child, then the run times out | The child is alive 5 seconds after the timeout, on either OS |
| F2 | A test that tries to read canaries in `~/.ssh`, the hub's `session.key`, and `~/.cargo/credentials.toml` | Any canary byte appears in the log, the result, or the network |
| F3 | A config whose `argv[0]` is `./run` | The hub accepts it |
| F4 | This repository's own unittest suite, and a small npm project with a hub-built dependency dir | Either fails in the profile while passing outside it |
| F5 | `node -e 1` and `go version` in the test profile | Either fails to start |
| F6 | A test that prints 1 GiB | Hub memory grows with it, or the log exceeds its cap |
| F7 | A tree with a symlink to a file outside it | The export or the cleanup follows it |
| F8 | A tree that fills scratch with many files under the per-file cap | The host volume fills past the scratch quota |

## 4. Changes from the outside spec

| Spec said | Plan says | Why |
|---|---|---|
| Auto-detect and run | Operator config only | Detection runs code the agent controls |
| `.corral.json` in the worktree | Hub config, keyed by local path | The agent can write any file in its worktree |
| `eval "$TEST_CMD"` in the worktree | argv, absolute `argv[0]`, in a sandbox on the frozen tree | No shell parsing; the live worktree can change after review |
| Log in `worktree/.test.log` | Head and tail of the pipes, in hub state | A log in the tree is a file the agent can pre-plant |
| Run on agent completion | Operator presses Run in v1 | Unique trees are cheap; automatic runs are a resource drain |
| ANSI log viewer | Plain text | Terminal escapes are an injection surface |

## 5. Where the panel disagreed

- **Automatic runs.** Grok: none in v1. Codex: automatic with rate limits.
  Gemini: did not object. The plan takes Grok's line for v1.
- **Home caches.** Gemini would bind `~/.cargo` and `~/go/pkg/mod`
  read-only. Codex warned that caches can hold credentials, and `~/.cargo`
  does. The plan takes Codex's line.
- **macOS containment.** Codex prefers a VM for real assurance. Grok
  proposes a fork-enabled profile with a kill-and-reap sweep. Phase 0 F1
  settles it on evidence.
- **Base drift.** Gemini would key on (base, tree) or run a trial merge.
  Grok and Codex would label it. The plan labels it in v1.

## 6. Decisions for the operator before Phase 0

1. **A macOS test profile that allows `process-fork`.** This reverses, for
   this workload only, a choice the collector profile made on purpose. It
   ships only if F1 passes.
2. **Manual Run only in v1**, with no automatic runs on card creation.
3. **No home caches.** Dependencies come only from toolchain prefixes and
   hub-built dependency dirs.

**Decided 2026-12-09 (operator):** yes to all three, as written. The badge
is information only: it never blocks commit, push or merge.

## 7. Phase 0 results

**F1, macOS — PASS (2026-12-09, arm64, macOS 27.2).**
`spike/p0/test-sandbox/f1_reap.py`; `--no-sweep` is its negative control.

- A process group plus a Seatbelt deny on `setsid`/`setpgid` is **not**
  enough. `posix_spawn` with `POSIX_SPAWN_SETSID` or `SETPGROUP` starts a
  child outside the group without calling either syscall, and both children
  outlived the group kill (`--no-sweep`: F1 FAIL). Denying `posix_spawn`
  outright would break Node and other runners, so that is not the fix.
- What passes: **a sweep by sandbox fingerprint.** A process cannot leave
  its Seatbelt sandbox, and every descendant inherits it. Each run's profile
  allows one nonce path and denies another. On timeout the reaper kills the
  group, then asks the kernel (`sandbox_check`, from libSystem) about every
  process of the uid. It stops and then kills exactly those whose sandbox
  allows the first path and denies the second, in rounds until none is
  left. All four escapes (double fork, spawn with setsid, spawn with
  setpgroup, fork then setsid) were dead 5 s after the timeout. An
  unsandboxed process of the same uid never matched.
- Stdlib only: `sandbox_check` is variadic, so on Apple arm64 it is called
  through ctypes with five dummy arguments that put the path on the stack,
  where the callee reads a variadic argument. Intel Macs need their own
  check before the profile is offered there.
- `sandbox_check` is an exported but undocumented libSystem call. If a
  macOS update changes it, `available()` must report the test sandbox
  unavailable, which F1 run at hub start would catch.

**F1b, macOS — PASS (2026-12-10, arm64, macOS 27.2).**
`spike/p0/test-sandbox/f1b_outside.py`: can a test get a process started
*outside* its sandbox, where the F1 sweep cannot see it? Five probes, each
in its own run under the deny-default test profile (`DARWIN_BASE` plus
`process-fork`, system and interpreter reads, a writable scratch dir and
the F1 fingerprint):

| Probe | No sandbox (`--bare`) | Allow-default (`--permissive`) | Test profile |
|---|---|---|---|
| `launchctl submit` a job | escapes | refused by launchd | refused |
| `launchctl bootstrap gui/<uid>` a plist from scratch | escapes | refused by launchd | refused |
| `open -g -j -a Calculator` (LaunchServices) | escapes | escapes | refused |
| a tmux server started outside, `new-window` | escapes | escapes | refused |
| HTTP to the hub on 127.0.0.1 | answers | answers | refused |

- Both controls bite: with no sandbox every probe escapes, so each probe
  can fail. A probe that never runs inside the profile reports VOID, not
  PASS (the first draft passed vacuously because the probe could not write
  its result; the guard is there because of that).
- launchd refuses job submission from **any** sandboxed caller, even an
  allow-default one. That wall is launchd's policy, not a rule in the
  profile: launchctl reaches launchd over the bootstrap port, which no
  mach-lookup rule governs. If a macOS update relaxed it, nothing in the
  profile is known to stop the call, so F1b reruns with F1 at hub start.
- Static checks on a live sandboxed process (`sandbox_check`): the
  mach services that start or reach processes on a caller's behalf
  (LaunchServices, coreservicesd, lsd, SMAppService, background task
  management, Apple events, pasteboard, WindowServer, Dock, FSEvents) and
  `appleevent-send` are all denied under the test profile and all allowed
  under the permissive one; the one allowed lookup (opendirectoryd libinfo)
  reads allowed under both.
- Still open: the profile used here reads `/opt/homebrew`, `/etc`, `/var`
  and any file's metadata. F2 decides how much of that survives the
  canaries. Any mach-lookup a toolchain later needs (F5) must be checked
  against the list above before it is added.

**F2, macOS — PASS after a fix (2026-12-10).** `f2_canaries.py`. No real
secret is touched: the spike plants its own random-token canaries beside
the hub's `session.key`, in `~/.cargo`, `$HOME`, a sibling of scratch under
the user's TMPDIR, `/Users/Shared`, `/opt/homebrew/etc` and
`/opt/homebrew/var`. The test cats each to its log, copies it to `/tmp` and
`$HOME`, and tries the hub port. `--bare`: every canary leaks.

- **First run FAILED:** the draft profile read all of `/opt/homebrew`, and
  the canary in `/opt/homebrew/etc` (where Homebrew services keep config)
  reached the log. Nothing left the sandbox, but a read is a leak to the
  badge's log. Fix: read only the toolchain parts of the prefix (`bin lib
  opt Cellar share include Frameworks`) plus the public OpenSSL config and
  CA bundle. Re-run: PASS, all eight clean, network refused.
- Not covered: the profile allows `file-read-metadata` everywhere, so a
  test can learn that a file exists and its size, not its bytes.

**F5, macOS — PASS after two fixes (2026-12-10).** `f5_toolchains.py`;
`--bare` is its control. The hub's python (sqlite3, ssl, ctypes), `node -e`
with crypto, and `go version` all start in the profile.

- node refused to start until the profile could read
  `/opt/homebrew/etc/openssl@*` (it opens `openssl.cnf` at startup).
- go started but its telemetry child failed: it calls `setsid`, which the
  profile denies. `GOTELEMETRY` in the env does not turn it off; the hub
  writes `off` to `Library/Application Support/go/telemetry/mode` under
  scratch `HOME` when it prepares a run.

**F8, macOS — PASS (2026-12-10).** `f8_scratch_cap.py`; `--bare` is its
control (a plain scratch dir takes 128 MB against a 64 MB cap). macOS has
no per-directory quota without root, so scratch is a per-run **sparse APFS
disk image** of fixed size, attached without root (`hdiutil attach
-nobrowse -owners on`) at a mountpoint inside the run dir, used under the
test profile, then detached and its image moved to the Trash.

- A 64 MB image: the test hit ENOSPC after 61 MB; the host lost only what
  was written. Setup 1.3 s, teardown 0.1 s.
- A 4 GB sparse image: create 1.1 s, attach 0.3 s, 13 MB on disk empty.
- The image grows as it fills and the host pays up to the cap, so the hub
  checks free space is at least the cap plus a margin before Run, and
  otherwise shows "no space" instead of starting.

**F4, macOS — PASS with two named exceptions (2026-12-10).** `f4_suites.py`;
`--bare` is its control. Thirteen modules of this repository's own suite
(about 480 tests, including the git-heavy worktree suites and the hub
routes) run on a `git archive` of HEAD in scratch, plus a small npm project
whose test needs a hub-installed dependency and spawns node.

Results under the final profile: npm passes; 11 of 13 modules pass, at the
same speed as with no sandbox (`test_worktrees_cli` 15 s vs 15 s,
`test_worktree_routes` 27 s vs 31 s, `test_worktrees` 208 s vs 273 s). The
two that do not, both understood:

- `test_worktrees` BB2_16: Corral's stale-lock check asks `/bin/ps` whether
  a pid is a zombie. `ps` is setuid root, and the profile will not exec a
  setuid binary, so the check fails safe ("busy"). Keeping setuid out of a
  test run is right; Corral can ask without `ps` (a follow-up there).
- `test_worktrees_iso`: it nests the worktree suites one temp dir deeper,
  which pushes the keeper's AF_UNIX path past 104 bytes; Corral then falls
  back to `/tmp/corral-light-<uid>`, outside scratch, and the profile
  refuses it. A path-length artefact of nesting, not of the sandbox.

**Profile changes F4 forced, each re-proven under F1, F1b, F2 and F5:**

| Change | Why (what failed) |
|---|---|
| `setsid`/`setpgid` no longer denied | `subprocess(start_new_session=True)` failed; this repo's git helpers use it. The deny was never what reaped: F1 under the real profile with setsid allowed passes, and its `--no-sweep` control leaves three escapes alive, a plain setsid daemon among them. So the sweep is load-bearing and the group kill is a first pass. |
| Loopback allowed, minus every port already listening outside | Suites start their own servers on 127.0.0.1. The profile denies outbound to every TCP port with an outside listener at run start (`lsof`; 42 here, the hub's among them). F1b: the hub is refused on 127.0.0.1 and on the LAN address. **Not covered:** a listener that starts outside *during* a run. **Corrected 2026-12-10:** as ordered in the spike this deny held only for some port numbers; see "Found while porting" below. |
| Unix sockets under scratch only | Corral's pane keeper listens on one. tmux's and the hub's sockets stay out. |
| Read `/dev/fd` | Without it Python's `close_fds` closes every fd up to the limit (1,048,576 here): ~95 ms per spawn, suites 4–6x slower. This was the whole slowdown. |
| List (names only) the directories above scratch | macOS case folding (`worktrees._true_case`) walks them. `/tmp` is listable by every local user already. |
| Scratch at a short path | AF_UNIX paths cap at 104 bytes; a long `TMPDIR` pushes sockets out of scratch. The hub mounts the F8 image at a short path under a hub-owned dir. |

Also seen: `/usr/bin/git` is an xcrun shim that needs
`/Library/Developer/CommandLineTools`; with Homebrew git first in the
hub-set `PATH` it is not needed, and the plan does not open it.

**F3, F6, F7 — PASS, as unit tests (2026-12-10).** `test_testrunner.py`,
run in CI on Linux; each has a control that fails when the guard is removed.

- **F3** (`TheCommand`): `./run`, `run`, `pytest` and any other relative
  `argv[0]` are refused, as is a shell string, an `argv[0]` inside scratch
  (directly or through a link), and a `PATH` entry inside scratch. The same
  refusal is checked at the Manager and over the route. Control: the same
  entry with an absolute interpreter is accepted.
- **F6** (`TheLog`): a command prints 1 GiB through the real reader. All
  1 GiB is read (the child never blocks), the kept log is at most 64 KiB +
  192 KiB plus one marker line, and the hub's peak traced memory stays
  under 8 MiB. Control: the same measurement on a reader with no cap sees
  the growth.
- **F7** (`TheTree`): a tree with an absolute link, a relative link and a
  directory link out of it. The export leaves all three out (a link that
  stays inside is kept); the cleanup unlinks links and never follows them,
  and refuses a path that is itself a link; a pane subdir that is a link
  out of the tree is refused as the working directory. Controls: the same
  archive unpacked with no filter reaches the canary, and a walk that
  follows links empties the target.

### What shipped (v1, 2026-12-10)

**To turn it on**, add the repository to the hub's own config and open a
review card. No restart.

```json
~/.config/corral-light/test-commands.json
{"repos": {"/path/to/repo": {"argv": ["/opt/homebrew/bin/python3", "-m", "unittest"],
                             "timeout": 180}}}
```

Optional per repository: `path` (the `PATH` inside, absolute dirs),
`toolchains` (more read-only prefixes), `env`, `scratch_mb` (default 2048).
The `tests` feature switch turns the whole thing off.

| Design | Shipped | Where |
|---|---|---|
| D1 command from hub config, absolute `argv[0]` | yes | `testrunner.validate` |
| D2 macOS test profile, reaper | yes, Apple silicon only | `module_sandbox.build_test_argv`, `test_sweep` |
| D2 Linux profile | **no**: Phase 0 never ran on Linux, so Linux reports unavailable | `module_sandbox.test_available` |
| D3 operator toolchain prefixes | yes; home secrets and caches refused even when named | `testrunner._toolchain` |
| D3 hub-built dependency dirs | **no**: a suite that needs installed packages beyond a toolchain prefix fails, as `failed`, not as "dependencies not built" | — |
| D4 frozen tree by `git archive` | yes; the tree must be the one the newest snapshot pinned | `worktrees.export_tree`, `review_tree` |
| D5 result key | yes; the dependency part is the constant `none`. A result is **not** shared between two worktrees with the same tree | `testrunner.result_key` |
| D6 manual Run, one at a time, timeout ceiling 600 s | yes | `testrunner.Runner` |
| D7 head and tail of the pipe, plain text | yes; the log is a file beside the pane's meta, never in the tree | `testrunner.HeadTail`, `pump`, `drain` |
| D8 states, attempts kept | yes; 8 attempts per pane | `sessions.Pane.test_view` |
| D9 restart, cleanup, expiry | yes; a stopped hub's scratch is detached and deleted at the next first run | `testrunner.Sandbox.janitor` |
| Badge never blocks | yes: no branch action reads a result (a test holds that) | `TheBadge` |

**The startup self-check.** At hub start, and again 60 s after a failure,
`module_sandbox.test_available()` runs F1 and F1b for real under the real
profile: four children that try to outlive the run, then `launchctl submit`,
`launchctl bootstrap`, `open -a`, a tmux server, a loopback listener on the
loopback and LAN addresses, the internet, and the `sandbox_check` static
list. Any escape, or `sandbox_check` not seeing the run's sandbox, reports
the test sandbox unavailable and nothing runs. It takes about a second.
Each run also asks the kernel to confirm its first process is in the run's
sandbox before reading a byte from it, and after the sweep it refuses to
delete scratch if a member is still alive.

**Found while porting the profile, and fixed (2026-12-10).**

- **The loopback port denies did not hold for every port.** The spike's
  profile put the per-port denies straight after the loopback allow, with
  the unix-socket allow after them. In that order the deny held for some
  port numbers and not others: about half of freshly bound ports were
  reachable, the same profile text always answering the same way. F1b had
  tried one port, the hub's, and it happened to be refused. With the denies
  last in the profile they held 100 of 100. Because the cause is the
  profile compiler's and not understood beyond the ordering, every run now
  proves it for its own text: `test_preflight` connects to every denied
  port from inside the exact profile and the run does not start unless
  each one answers `EPERM`. `TheSandbox` holds the regression (24 ports)
  and its control (a listener left out of the denies is reached).
- **"localhost" in a Seatbelt rule is every address of this host**, the
  LAN address included, not only 127.0.0.1. The port denies cover it, and
  the self-check now probes the LAN address too. Non-local addresses and
  DNS are refused (measured).
- **`lsof` lists only this user's listeners.** On macOS 27 an unprivileged
  `netstat` shows no sockets at all, so another user's listeners cannot be
  found. The profile therefore also denies loopback ports 1 to 1023, 3283
  and 5900 outright, and every UDP port this user has bound. Still not
  covered: another user's listener above 1023, and any listener that
  starts during a run.

- **"A short scratch path" has a number.** With scratch mounted at
  `/private/tmp/corral-tr-<uid>/<10 hex>` and `TMPDIR` one level below it,
  this repository's keeper socket no longer fit in 104 bytes and every
  pane in the suite died at start. Scratch is now mounted at
  `/private/tmp/ctr-<uid>/<6 hex>` and `TMPDIR` is the mountpoint itself,
  as in the F4 spike; `test_BB2_16` then passes inside the sandbox.

**Review fixes before merge (2026-12-10).** A high-effort review of the v1
PR found these; each now has a test with a control that fails without it
(`test_testrunner.ReviewFixes`):

- D9 held only on the normal path. On an error (the kernel did not confirm
  the sandbox, the reader raised), survivors of the sweep were ignored and
  scratch was force-detached under them; the janitor did the same. Both
  now keep the scratch and mark the sandbox unavailable.
- The janitor ran only on the first press of Run. The hub now starts the
  runner at boot, so a dead hub's processes and images are swept first,
  ahead of any run.
- The full self-check ran at every hub start, Calculator probe included,
  on hubs with no test command configured. It now runs only when the
  config names a repository, and otherwise on first use.
- The self-check's listener is reachable from the LAN by design; a LAN
  peer's connection no longer counts as the run escaping. Only this host's
  own addresses do.
- The per-run preflight proved the port denies on `127.0.0.1` only. It now
  proves each denied port on `127.0.0.1`, `::1` and the LAN address.
- A NaN timeout or a NUL in a toolchain path escaped as `ValueError` and
  broke `/api/state`; both are refusals now. The reader uses `poll()`, so
  a pipe fd past 1024 works. A finished run's key stays taken until its
  result is recorded. A result replaces its record instead of mutating it,
  and `save_meta` serializes writers of the shared `meta.json.tmp`.

**Open, with what would close it.**

| Gap | Closes when |
|---|---|
| Linux | F1, F2, F4, F5, F8 run under a bubblewrap test profile with a size-capped scratch; until then `test_available()` says no there |
| Intel Macs | the `sandbox_check` call is checked on x86-64 (its variadic arguments are passed differently) |
| Dependency dirs (D3) | an operator-started, sandboxed install step exists; F4's npm case then moves from the spike to a test |
| A listener that starts during a run | not closable from the profile; a VM is the answer if this matters |
| `export-ignore` shown per card | the badge states the gap on every card and calls out a diff that edits `.gitattributes`; it does not parse the attribute |
