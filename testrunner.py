"""The test runner behind the review card's badge (docs/test-runner-plan.md).

The operator presses Run tests on a review card; the hub runs the
repository's test command on the card's frozen tree, in the test sandbox,
and the card shows what happened. Information only: nothing here can block
a commit, a push or a merge.

The sandbox is the boundary, not the command (plan §1). The operator picks
`pytest`, but pytest imports the agent's conftest.py, so everything below
treats the code under test as hostile:

- The command comes only from the hub's own config, keyed by the
  repository's path on this host (D1):

      ~/.config/corral-light/test-commands.json
      {"repos": {"/srv/code/proj": {"argv": ["/opt/homebrew/bin/python3",
                                             "-m", "unittest"],
                                    "timeout": 180}}}

  An argv list, never a shell string. argv[0] is absolute and outside
  scratch; `./run` is refused, because that is a file from the agent's tree.
  Nothing in the tree is read to choose or change the command.
- It runs on a copy of the frozen tree in a fixed-size scratch volume, in
  the test profile of module_sandbox, with no network beyond its own
  loopback servers. When the sandbox is unavailable nothing runs.
- The hub reads only the run's output pipe, keeping the first 64 KiB and
  the last 192 KiB (D7). It never reads a file the run wrote.
- After the run every process it started is killed, by sandbox fingerprint,
  before scratch is deleted (D9).

Not built in v1, and the badge says so where it matters: hub-built
dependency dirs (D3), automatic runs, a trial merge with the base, Linux.

This module runs no git: the caller hands in a function that exports the
tree (worktrees.export_tree).
"""
import errno
import hashlib
import json
import math
import os
import queue
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import module_sandbox as _msb

DEFAULT_TIMEOUT_S = 180
MAX_TIMEOUT_S = 600                     # the ceiling on the operator's timeout (D6)
DEFAULT_SCRATCH_MB = 2048
MIN_SCRATCH_MB, MAX_SCRATCH_MB = 64, 16384
FREE_MARGIN_MB = 1024                   # the host keeps this much beyond the cap (F8)
LOG_HEAD, LOG_TAIL = 64 << 10, 192 << 10
PANE_QUEUE_CAP = 2                      # attempts one pane may have queued or running
QUEUE_CAP = 8
DRAIN_GRACE_S = 2.0
CONFIRM_S = 5.0
MAX_ARGV, MAX_ARG = 64, 4096
ACTIVE = ("queued", "running")
STATES = ("queued", "running", "passed", "failed", "timed_out", "error", "unavailable")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_HUB_SET = ("HOME", "TMPDIR", "PATH")
# Under $HOME these are refused as a toolchain even when the operator names
# them: credentials, and the home caches decision 3 keeps out (~/.cargo
# holds a registry token). Anything that contains one is refused too.
HOME_REFUSED = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".key",
                ".netrc", ".npmrc", ".pypirc", ".claude", ".codex", ".local/share",
                "Library", ".cargo", ".npm", ".cache", ".gradle", ".m2", "go/pkg")


class ConfigError(ValueError):
    """The operator's test command is refused; the message says why."""


class Busy(Exception):
    """The run was not queued; .reason is machine-readable."""

    def __init__(self, reason, detail):
        self.reason, self.detail = reason, detail
        super().__init__(detail)


class RunError(Exception):
    """A run could not start or finish cleanly: (state, what the badge says)."""

    def __init__(self, state, detail):
        self.state, self.detail = state, str(detail)[:400]
        super().__init__(self.detail)


# ── the operator's command (D1, D3) ──────────────────────────────────────

def config_path():
    return Path(os.environ.get("CORRAL_LIGHT_CONFIG_DIR",
                               Path.home() / ".config/corral-light")) / "test-commands.json"


def state_dir():
    return Path(os.environ.get("CORRAL_LIGHT_STATE")
                or Path.home() / ".local" / "share" / "corral-light")


def _inside(path, root):
    path, root = str(path).rstrip("/"), str(root).rstrip("/")
    return path == root or path.startswith(root + "/")


def _outside_scratch(p, what):
    root = _msb.test_scratch_root()
    for form in (os.path.normpath(p), os.path.realpath(p)):
        for r in (root, os.path.realpath(root)):
            if _inside(form, r):
                raise ConfigError(f"{what} may not be inside the scratch dir: {p!r}")


def _toolchain(p):
    """One operator-declared read-only prefix, canonical, or ConfigError."""
    if not isinstance(p, str) or not os.path.isabs(p):
        raise ConfigError(f"a toolchain must be an absolute path: {p!r}")
    real = os.path.realpath(p)
    if not os.path.isdir(real):
        raise ConfigError(f"a toolchain must be an existing directory: {p!r}")
    _outside_scratch(real, "a toolchain")
    home = os.path.realpath(os.path.expanduser("~"))
    if real == "/" or _inside(home, real):
        raise ConfigError(f"a toolchain may not contain the home directory: {p!r}")
    hub = [os.path.realpath(str(state_dir())), os.path.realpath(str(config_path().parent))]
    refused = [os.path.join(home, r) for r in HOME_REFUSED] + hub
    for r in refused:
        if _inside(real, r) or _inside(r, real):
            raise ConfigError(f"a toolchain may not expose {r}: {p!r}")
    return real


def validate(spec):
    """One repository's entry -> the command the hub will run, or ConfigError.
    The result is plain JSON; its digest is part of a result's key."""
    try:
        return _validate(spec)
    except ConfigError:
        raise
    except (ValueError, TypeError, OverflowError) as e:  # NaN, an embedded NUL, ...
        raise ConfigError(f"the entry is refused ({type(e).__name__})") from e


def _validate(spec):
    if not isinstance(spec, dict):
        raise ConfigError("the entry must be an object with an argv list")
    argv = spec.get("argv")
    if isinstance(argv, str):
        raise ConfigError("argv must be a list, never a shell string")
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGV:
        raise ConfigError(f"argv must be a list of 1 to {MAX_ARGV} strings")
    for a in argv:
        if not isinstance(a, str) or not a or "\0" in a or len(a) > MAX_ARG:
            raise ConfigError("every argv item must be a non-empty string")
    a0 = argv[0]
    if not os.path.isabs(a0):
        # F3. `./run`, `run` or `pytest` would be looked up in the tree or
        # on PATH; in the tree it is a file the agent wrote.
        raise ConfigError(f"argv[0] must be an absolute path, not {a0!r}: a relative "
                          "command could be a file from the agent's tree")
    if os.path.normpath(a0) != a0:
        raise ConfigError(f"argv[0] must be a plain absolute path: {a0!r}")
    _outside_scratch(a0, "argv[0]")
    if not os.path.isfile(a0) or not os.access(a0, os.X_OK):
        raise ConfigError(f"argv[0] is not an executable file on this host: {a0!r}")
    timeout = spec.get("timeout", DEFAULT_TIMEOUT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError("timeout must be a number of seconds")
    timeout = int(min(max(timeout, 1), MAX_TIMEOUT_S))
    path = spec.get("path", _msb.TEST_PATH.split(":"))
    if not isinstance(path, list) or not path:
        raise ConfigError("path must be a list of absolute directories")
    for d in path:
        if not isinstance(d, str) or not os.path.isabs(d) or ":" in d or "\0" in d:
            raise ConfigError(f"path entries must be absolute directories: {d!r}")
        _outside_scratch(d, "a PATH entry")
    tools = spec.get("toolchains", [])
    if not isinstance(tools, list):
        raise ConfigError("toolchains must be a list of directories")
    tools = sorted({_toolchain(t) for t in tools})
    env = spec.get("env", {})
    if not isinstance(env, dict):
        raise ConfigError("env must be an object of strings")
    for k, v in env.items():
        if not isinstance(k, str) or not _ENV_NAME.match(k) or not isinstance(v, str) \
                or "\0" in v:
            raise ConfigError(f"env {k!r} must be a plain name with a string value")
        if k in _HUB_SET:
            raise ConfigError(f"the hub sets {k}; it cannot be configured")
    mb = spec.get("scratch_mb", DEFAULT_SCRATCH_MB)
    if isinstance(mb, bool) or not isinstance(mb, int):
        raise ConfigError("scratch_mb must be a whole number of megabytes")
    mb = min(max(mb, MIN_SCRATCH_MB), MAX_SCRATCH_MB)
    return {"argv": list(argv), "timeout": timeout, "path": list(path), "toolchains": tools,
            "env": dict(sorted(env.items())), "scratch_mb": mb}


_CONFIG_CACHE = {}


def _load(path):
    """({real repo path: raw entry}, problem). Read again only when the file changed."""
    path = Path(path or config_path())
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}, None
    except OSError as e:
        return {}, f"{path.name} is unreadable ({type(e).__name__})"
    sig = (str(path), st.st_mtime_ns, st.st_size)
    if _CONFIG_CACHE.get("sig") == sig:
        return _CONFIG_CACHE["val"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        repos = data.get("repos") if isinstance(data, dict) else None
        if not isinstance(repos, dict):
            raise ValueError("no repos object")
        val = ({os.path.realpath(k): v for k, v in repos.items() if os.path.isabs(str(k))}, None)
    except (OSError, ValueError) as e:
        val = ({}, f"{path.name} is unreadable ({type(e).__name__}); no test command is "
                   "configured by it")
    _CONFIG_CACHE.update(sig=sig, val=val)
    return val


def any_configured(path=None):
    """Whether the config names any repository (valid or not)."""
    repos, problem = _load(path)
    return bool(repos) or bool(problem)


def command_for(repo, path=None):
    """The validated command for the repository at `repo` (its path on this
    host, never a remote URL the agent can edit); None when there is none.
    Raises ConfigError for an entry that is refused."""
    repos, problem = _load(path)
    if problem:
        raise ConfigError(problem)
    spec = repos.get(os.path.realpath(str(repo)))
    return None if spec is None else validate(spec)


def command_digest(cmd):
    return hashlib.sha256(json.dumps(cmd, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def result_key(repo, tree, cmd):
    """What a result is bound to (D5): a change to any part makes it stale.
    v1 builds no dependency dir, so that part is the constant "none"."""
    parts = [os.path.realpath(str(repo)), str(tree), command_digest(cmd), "deps:none",
             _msb.TEST_PROFILE_VERSION]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


# ── the log (D7, F6) ─────────────────────────────────────────────────────

class HeadTail:
    """The first `head` and the last `tail` bytes of a stream of any length,
    in memory that does not grow with it."""

    def __init__(self, head=LOG_HEAD, tail=LOG_TAIL):
        self.head_cap, self.tail_cap = head, tail
        self.head, self.tail, self.total = bytearray(), bytearray(), 0

    def feed(self, chunk):
        self.total += len(chunk)
        room = self.head_cap - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk[-self.tail_cap:] if self.tail_cap else b""
            if len(self.tail) > 2 * self.tail_cap:
                del self.tail[:-self.tail_cap or None]

    @property
    def dropped(self):
        return max(0, self.total - len(self.head) - min(len(self.tail), self.tail_cap))

    def render(self):
        tail = bytes(self.tail[-self.tail_cap:]) if self.tail_cap else b""
        if not self.dropped:
            return bytes(self.head) + tail
        return (bytes(self.head) + f"\n… [{self.dropped} bytes left out] …\n".encode()
                + tail)


def _readable(fd, timeout):
    """poll(), not select(): a busy hub's pipe fd can be past FD_SETSIZE."""
    p = select.poll()
    p.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    return bool(p.poll(max(0, int(timeout * 1000))))


def pump(fd, sink, proc, deadline):
    """Feed the run's output to `sink` until it exits (True) or `deadline`
    passes (False). Never blocks past the deadline, whatever holds the pipe."""
    eof = False
    while True:
        if proc.poll() is not None:
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        if eof:                              # it closed its output and runs on
            try:
                proc.wait(timeout=min(left, 0.25))
            except subprocess.TimeoutExpired:
                pass
            continue
        if _readable(fd, min(left, 0.25)):
            chunk = os.read(fd, 65536)
            if chunk:
                sink.feed(chunk)
            else:
                eof = True


def drain(fd, sink, grace=DRAIN_GRACE_S):
    """What is left in the pipe after the run's processes are gone. Bounded:
    a survivor that still holds the other end cannot hang the reader."""
    end = time.monotonic() + grace
    os.set_blocking(fd, False)
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        if not _readable(fd, left):
            return
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            continue
        if not chunk:
            return
        sink.feed(chunk)


# ── cleanup that follows no link (D9, F7) ────────────────────────────────

def rmtree_nofollow(path):
    """Delete the tree at `path`. A symlink anywhere in it is unlinked, never
    followed, and `path` itself is refused when it is one. Locked dirs are
    unlocked first (a run can chmod what it made). -> '' or why not."""
    path = str(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return ""
    if not stat.S_ISDIR(st.st_mode):
        return f"{path} is not a directory; left alone"
    why = ""
    stack, order = [path], []
    while stack:
        d = stack.pop()
        order.append(d)
        try:
            os.chmod(d, 0o700)
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as e:
            why = why or f"{d}: {e}"
            continue
        for ent in entries:
            try:
                if ent.is_dir(follow_symlinks=False):
                    stack.append(ent.path)
                else:
                    os.unlink(ent.path)       # a file, or the link itself
            except OSError as e:
                why = why or f"{ent.path}: {e}"
    for d in reversed(order):
        try:
            os.rmdir(d)
        except OSError as e:
            why = why or f"{d}: {e}"
    return why


def tree_cwd(tree_dir, subdir):
    """Where the command starts: the pane's subdir of the exported tree when
    the tree has it, else the tree's root. A subdir that is a link out of
    the tree is refused (F7)."""
    tree_real = os.path.realpath(tree_dir)
    if not subdir:
        return tree_real
    want = os.path.join(tree_real, subdir)
    real = os.path.realpath(want)
    if not _inside(real, tree_real):
        raise RunError("error", "this pane's folder is a link out of the tree")
    return real if os.path.isdir(real) else tree_real


# ── one run in the sandbox ───────────────────────────────────────────────

class Sandbox:
    """The real backend: module_sandbox's test profile, a disk image for
    scratch and the fingerprint sweep. The only one the hub ever uses; the
    unit tests swap in a plain one to drive the reader and the cleanup on
    hosts with no test sandbox."""

    def available(self):
        return _msb.test_available()

    def prepare(self, run_id, cmd):
        """-> ctx with scratch mounted and empty tree, home and tmp dirs in it."""
        run_dir = state_dir() / "test-runs" / run_id
        run_dir.mkdir(parents=True, mode=0o700)
        cap = cmd["scratch_mb"]
        free = _msb.free_mb(str(run_dir))
        if free < cap + FREE_MARGIN_MB:
            rmtree_nofollow(run_dir)
            raise RunError("error", f"no space: scratch may grow to {cap} MB and this "
                                    f"volume has {free} MB free")
        root = _msb.ensure_test_scratch_root()
        # Short on purpose (F4): TMPDIR is the mountpoint itself, and a
        # suite's AF_UNIX sockets under it must fit in 104 bytes. Measured:
        # this repo's keeper socket did not fit under a path 15 bytes longer.
        mount = os.path.join(root, run_id[:6])
        ctx = {"id": run_id, "run_dir": str(run_dir), "mount": mount,
               "image": str(run_dir / "scratch.sparseimage"),
               "allow": str(run_dir / "allow"), "deny": str(run_dir / "deny")}
        try:
            (run_dir / "mount").write_text(mount, encoding="utf-8")     # for the janitor
            for f in (ctx["allow"], ctx["deny"]):
                open(f, "w").close()            # sandbox_check needs the path to exist
            os.mkdir(mount, 0o700)
            ctx["scratch"] = _msb.test_scratch_create(ctx["image"], mount, cap)
            for name, short in (("tree", "t"), ("home", "h")):
                ctx[name] = os.path.join(ctx["scratch"], short)
                os.mkdir(ctx[name], 0o700)
            ctx["tmp"] = ctx["scratch"]
            _msb.prepare_test_home(ctx["home"])
        except (OSError, _msb.SandboxError) as e:
            self.destroy(ctx)                   # nothing ran in it yet
            raise RunError("error", f"scratch: {e}") from e
        return ctx

    def argv(self, ctx, cmd):
        profile = dict(scratch=ctx["scratch"], home=ctx["home"], tmp=ctx["tmp"],
                       allow=ctx["allow"], deny=ctx["deny"], toolchains=cmd["toolchains"],
                       path=":".join(cmd["path"]),
                       env=dict({"LANG": "en_US.UTF-8"}, **cmd["env"]))
        ports = _msb.outside_listeners()
        leaked = _msb.test_preflight(ports=ports, **profile)
        if leaked:
            _msb.test_mark_unavailable(f"the test profile did not refuse loopback ports "
                                       f"{leaked[:8]}")
            raise RunError("unavailable", "the sandbox did not close this host's own "
                                          "services to the run; nothing was started")
        return _msb.build_test_argv(cmd["argv"], denied_ports=ports, **profile)

    def preexec(self, cmd):
        return _msb.test_limits_fn(cmd["timeout"] + 30)

    def confirm(self, ctx, proc):
        """The kernel must say the new process is in this run's sandbox, or
        the reaper could not find its children later."""
        end = time.monotonic() + CONFIRM_S
        while time.monotonic() < end:
            if _msb.in_test_sandbox(proc.pid, ctx["allow"], ctx["deny"]):
                return True
            if proc.poll() is not None:
                return True                     # over before it could be asked about
            time.sleep(0.02)
        return False

    def reap(self, ctx):
        _killed, left = _msb.test_sweep(ctx["allow"], ctx["deny"])
        return left

    def destroy(self, ctx):
        why = _msb.test_scratch_destroy(ctx.get("image"), ctx.get("mount"))
        if why:
            return why                          # still mounted: leave it for the janitor
        return rmtree_nofollow(ctx["run_dir"])

    def janitor(self):
        """Scratch a dead hub left behind: detach, delete. Only this hub's
        own runs (by its state dir), so a test hub never touches a live one's."""
        runs = state_dir() / "test-runs"
        try:
            names = os.listdir(runs)
        except OSError:
            return
        for name in names:
            d = runs / name
            try:
                mount = (d / "mount").read_text(encoding="utf-8").strip()
            except OSError:
                mount = ""
            root = os.path.realpath(_msb.test_scratch_root())
            if mount and os.path.dirname(mount) != root:
                mount = ""                      # not a path this code wrote
            if mount:
                _killed, left = _msb.test_sweep(str(d / "allow"), str(d / "deny"))
                if left:                        # D9: never delete under a live process
                    _msb.test_mark_unavailable(
                        "a test run's processes could not all be stopped")
                    continue
            if not _msb.test_scratch_destroy(str(d / "scratch.sparseimage"), mount):
                rmtree_nofollow(d)


def execute(cmd, export, subdir, backend, run_id=None, on_running=None):
    """Run `cmd` on the tree `export(dest, max_bytes)` writes. -> the result:
    {state, exit, seconds, log (bytes), logBytes, truncated, error}. Never
    raises; never leaves a process of the run alive behind a deleted scratch."""
    run_id = run_id or uuid.uuid4().hex[:10]
    sink = HeadTail()
    out = {"state": "error", "exit": None, "seconds": 0.0, "error": None}
    ctx = proc = None
    keep_scratch = False
    t0 = time.monotonic()
    try:
        ok, why = backend.available()
        if not ok:
            raise RunError("unavailable", why)
        ctx = backend.prepare(run_id, cmd)
        try:
            export(ctx["tree"], cmd["scratch_mb"] << 20)
        except OSError as e:
            full = e.errno == errno.ENOSPC
            raise RunError("error", "the tree does not fit in scratch" if full
                           else f"could not write the tree out: {e}") from e
        cwd = tree_cwd(ctx["tree"], subdir)
        argv = backend.argv(ctx, cmd)
        try:
            proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True, close_fds=True,
                                    preexec_fn=backend.preexec(cmd))
        except OSError as e:
            raise RunError("error", f"the command did not start: {e}") from e
        if on_running:
            on_running()
        t0 = time.monotonic()
        fd = proc.stdout.fileno()
        if not backend.confirm(ctx, proc):
            _kill_group(proc)
            _msb.test_mark_unavailable("sandbox_check no longer sees a run's sandbox")
            raise RunError("unavailable", "the kernel did not confirm the run was "
                                          "sandboxed; it was stopped")
        finished = pump(fd, sink, proc, t0 + cmd["timeout"])
        out["seconds"] = round(time.monotonic() - t0, 1)
        _kill_group(proc)                       # the leader's group, exited or not
        left = backend.reap(ctx)                # then everything else, by sandbox
        drain(fd, sink)
        if left:
            keep_scratch = True                 # D9: never delete under a live process
            _msb.test_mark_unavailable("a test run's processes could not all be stopped")
            raise RunError("error", f"{len(left)} process(es) of the run could not be "
                                    "stopped; its scratch was left in place")
        if not finished:
            out.update(state="timed_out",
                       error=f"stopped after {cmd['timeout']}s, the configured limit")
        else:
            rc = proc.returncode
            out.update(state="passed" if rc == 0 else "failed", exit=rc)
    except RunError as e:
        out.update(state=e.state, error=e.detail)
    except Exception as e:                       # noqa: BLE001 — a run never takes the hub down
        out.update(state="error", error=f"{type(e).__name__}: {e}"[:400])
    finally:
        if proc is not None:
            _kill_group(proc)
            try:
                proc.stdout.close()              # our end: nothing can hold us on it
            except OSError:
                pass
        if ctx is not None and not keep_scratch:
            try:
                left = backend.reap(ctx) if proc is not None else []
                if left:                          # D9, on every path: never delete
                    _msb.test_mark_unavailable(   # under a live process
                        "a test run's processes could not all be stopped")
                    why = (f"{len(left)} process(es) of the run could not be stopped; "
                           "its scratch was left in place")
                else:
                    why = backend.destroy(ctx)
            except Exception as e:               # noqa: BLE001
                why = f"{type(e).__name__}: {e}"
            if why:                               # survivors are always worth saying
                out["error"] = "; ".join(x for x in (out["error"], f"cleanup: {why}") if x)[:400]
    out.update(log=sink.render(), logBytes=sink.total, truncated=bool(sink.dropped))
    return out


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


# ── the queue: one run at a time (D6) ────────────────────────────────────

class Runner:
    """Queues runs and executes them one at a time on a worker thread.

    A job is {"id", "key", "pane", "cmd", "export", "subdir", "update"};
    update(**fields) is called with state changes and, at the end, the
    result of execute()."""

    def __init__(self, backend=None):
        self.backend = backend or Sandbox()
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self._active = {}                       # job id -> (key, pane)
        self._thread = None

    def submit(self, job):
        with self._lock:
            if any(k == job["key"] for k, _p in self._active.values()):
                raise Busy("busy", "these tests are already queued or running for this tree")
            if sum(1 for _k, p in self._active.values() if p == job["pane"]) >= PANE_QUEUE_CAP:
                raise Busy("busy", "this pane already has runs waiting")
            if len(self._active) >= QUEUE_CAP:
                raise Busy("busy", "too many test runs are waiting; try again shortly")
            self._active[job["id"]] = (job["key"], job["pane"])
            self._start_locked()
        self._q.put(job)

    def start(self):
        """Start the worker now (at hub start): its janitor then clears what
        a dead hub left before any run, and ahead of any run in the queue."""
        with self._lock:
            self._start_locked()
        return self

    def _start_locked(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="test-runner")
            self._thread.start()

    def busy(self):
        with self._lock:
            return bool(self._active)

    def _loop(self):
        try:
            self.backend.janitor()
        except Exception:                        # noqa: BLE001
            pass
        while True:
            job = self._q.get()
            try:
                res = execute(job["cmd"], job["export"], job.get("subdir"), self.backend,
                              run_id=job["id"],
                              on_running=lambda j=job: j["update"](state="running"))
            except Exception as e:               # noqa: BLE001
                res = {"state": "error", "error": f"{type(e).__name__}: {e}"[:400],
                       "log": b"", "logBytes": 0, "truncated": False, "exit": None,
                       "seconds": 0.0}
            try:
                job["update"](**res)
            except Exception as e:               # noqa: BLE001 — the pane may be gone
                print(f"corral-light: test run {job['id']}: result not recorded "
                      f"({type(e).__name__}: {e})", file=sys.stderr, flush=True)
            finally:                             # only now may the same key run again
                with self._lock:
                    self._active.pop(job["id"], None)
