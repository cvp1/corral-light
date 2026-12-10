"""The module sandbox: an allowlist bubblewrap profile (docs/finops-module-plan.md §3).

Used for a module's collector, CLI and doctor runs, and (with two extra
file binds) for the core's own `grok usage` runs (vendor_reports.py).

Not the blind reviewer's profile (review_sandbox.wrap starts from the host
root read-only and shares the network when no egress proxy is given).
Here the root is an empty tmpfs and only what is listed exists inside:

- /usr read-only; /bin, /sbin, /lib, /lib32, /lib64 as the host has them
  (symlinks into /usr on merged-/usr hosts, read-only binds otherwise);
- a few non-secret /etc files the loader and libc read;
- each declared read path read-only, the feed read-only, any extra
  (source, destination) file binds read-only;
- one writable dir (also HOME and the cwd); the tmpfs root remounted
  read-only so nothing else is writable;
- fresh /dev, /proc (own pid namespace), private /tmp;
- --unshare-all without --share-net: no host loopback (the hub), no
  internet, no abstract unix sockets;
- --die-with-parent, --new-session, every capability dropped, no nested
  user namespaces; --clearenv, then only the variables given.

Nothing else from $HOME exists: not session.key, not ~/.ssh, not any
lane's login. `available()` says whether this host can do it.
Phase 0 prototype and measurements: spike/p0/sandbox/, docs/finops-phase0.md.

On macOS the same interface builds a Seatbelt profile run by
/usr/bin/sandbox-exec (docs/finops-macos-sandbox.md): deny by default;
read-only system paths, the interpreter's own prefix (plus the keg
library dirs its extension modules link to) and each declared read;
metadata only on the parent folders of what is allowed; one
writable dir; no network, or for a fetcher outbound to one loopback
proxy port only; a cleared environment. There are no mount namespaces,
so a file bind whose destination lies outside the data dir is a path
alias (the source path is used and allowed), and one inside it is a
copy. Every path is passed as a profile parameter, never spliced in.
"""
import functools
import glob
import os
import resource
import shutil
import subprocess
import sys
import sysconfig
import time

import review_sandbox

SYSTEM_TOPS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64")
# What the loader and libc read. No shadow, no TLS keys, no resolv.conf.
ETC_FILES = ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
             "/etc/localtime", "/etc/passwd", "/etc/group", "/etc/nsswitch.conf")
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"

# Resource limits applied to the sandboxed process tree (inherited through
# bwrap). Address space is generous: a Python collector reading big JSONL
# needs room, and a runaway is still stopped.
# nproc is headroom ABOVE the user's current process count: RLIMIT_NPROC
# counts every thread of the real uid, not just this tree.
LIMITS = {"as_bytes": 2 << 30, "nproc": 128, "fsize_bytes": 1 << 30, "nofile": 1024}


def user_tasks():
    """Tasks (threads) this uid runs now, or None when they cannot be
    counted. RLIMIT_NPROC counts them all, so the cap must sit above this
    count or bwrap cannot even start. Call it in the parent, never after
    fork. macOS counts processes, not threads, and has no /proc: ps."""
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["/bin/ps", "-x", "-U", str(os.getuid()), "-o", "pid="],
                               capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return len(r.stdout.split()) if r.returncode == 0 else None
    uid, n = os.getuid(), 0
    try:
        pids = os.listdir("/proc")
    except OSError:
        return None
    for d in pids:
        if d.isdigit():
            try:
                if os.stat("/proc/" + d).st_uid == uid:
                    n += len(os.listdir(f"/proc/{d}/task"))   # threads count too
            except OSError:
                pass
    return n


class SandboxError(ValueError):
    """A path the profile refuses to mount."""


def _bwrap():
    return os.environ.get("CORRAL_BWRAP", review_sandbox.BWRAP)


def _real(p, what, *, want_dir=None):
    p = str(p)
    if not os.path.isabs(p):
        raise SandboxError(f"{what} must be an absolute path: {p!r}")
    real = os.path.realpath(p)          # bind the target, never a swappable link
    if not os.path.exists(real):
        raise SandboxError(f"{what} does not exist: {p!r}")
    if want_dir and not os.path.isdir(real):
        raise SandboxError(f"{what} must be a directory: {p!r}")
    if real == "/":
        raise SandboxError(f"{what} may not be the filesystem root")
    return real


def _overlaps(a, b):
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def build_argv(argv, *, read_only=(), feed_dir=None, data_dir, file_binds=(), env=None,
               writable_extra=(), proxy_port=None):
    """-> the bwrap argv that runs `argv` inside the profile.

    read_only: absolute paths bound read-only at their own resolved path.
    feed_dir: bound read-only at its own path (None: no feed).
    data_dir: the one writable dir; HOME and the cwd.
    file_binds: (source, destination) pairs bound read-only; the
      destination may lie inside data_dir (a scratch home), where the
      parent dirs are created by bwrap.
    writable_extra: further dirs bound writable at their own path (a
      module's config dir, for its interactive setup only).
    env: the complete environment inside, beyond PATH and HOME (which the
      profile sets). Nothing from the caller's environment crosses.
    proxy_port: macOS only, a loopback port the process may connect to
      (the fetcher's egress proxy); Linux reaches its proxy by a bound
      unix socket instead."""
    if not argv:
        raise SandboxError("argv is empty")
    if sys.platform == "darwin":
        return _darwin_argv(argv, read_only=read_only, feed_dir=feed_dir, data_dir=data_dir,
                            file_binds=file_binds, env=env, writable_extra=writable_extra,
                            proxy_port=proxy_port)
    data = _real(data_dir, "data dir", want_dir=True)
    reads = [_real(p, "read path") for p in read_only]
    feed = _real(feed_dir, "feed dir", want_dir=True) if feed_dir else None
    for r in reads + ([feed] if feed else []):
        if _overlaps(data, r):
            raise SandboxError(f"data dir and read path overlap: {data!r} / {r!r}")
    rw = [_real(p, "writable dir", want_dir=True) for p in writable_extra]
    for w in rw:
        for r in reads + ([feed] if feed else []):
            if _overlaps(w, r):
                raise SandboxError(f"writable dir and read path overlap: {w!r} / {r!r}")
    # The interpreter's own files, when they live outside /usr (a toolcache,
    # pyenv or venv Python): without them bwrap cannot even exec it. Read-only,
    # and never a dir that would bring HOME or a writable dir into view.
    py_roots = _linux_python_roots()
    home = os.path.realpath(os.path.expanduser("~"))
    for p in py_roots:
        if home == p or home.startswith(p.rstrip("/") + "/"):
            raise SandboxError(f"interpreter dir would expose HOME: {p!r}")
        for w in [data] + rw:
            if _overlaps(w, p):
                raise SandboxError(f"interpreter dir and writable dir overlap: {p!r} / {w!r}")
    binds = []
    for src, dst in file_binds:
        s = _real(src, "bound file")
        if not os.path.isabs(str(dst)) or ".." in str(dst).split("/"):
            raise SandboxError(f"bind destination must be absolute and plain: {dst!r}")
        binds.append((s, str(dst)))

    a = [shutil.which(_bwrap()) or _bwrap(),
         "--unshare-all", "--unshare-user", "--disable-userns",
         "--die-with-parent", "--new-session", "--cap-drop", "ALL",
         "--tmpfs", "/", "--ro-bind", "/usr", "/usr"]
    for top in SYSTEM_TOPS:
        if os.path.islink(top):
            a += ["--symlink", os.readlink(top), top]
        elif os.path.isdir(top):
            a += ["--ro-bind", top, top]
    for f in ETC_FILES:
        if os.path.exists(f):
            a += ["--ro-bind", f, f]
    for p in py_roots:
        a += ["--ro-bind", p, p]
    a += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    for r in reads:
        a += ["--ro-bind", r, r]
    if feed:
        a += ["--ro-bind", feed, feed]
    a += ["--bind", data, data]
    for w in rw:
        a += ["--bind", w, w]
    for s, d in binds:
        a += ["--ro-bind", s, d]
    a += ["--remount-ro", "/"]
    full = dict(env or {})
    full.update({"PATH": SANDBOX_PATH, "HOME": data})
    a += ["--clearenv"]
    for k in sorted(full):
        a += ["--setenv", k, str(full[k])]
    a += ["--chdir", data, "--"]
    return a + [str(x) for x in argv]


# ── macOS: Seatbelt ─────────────────────────────────────────────────────

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Read-only system paths every process needs (measured on macOS 27: dyld
# also reads the root directory itself, which lists only top-level names).
DARWIN_SYSTEM = ("/usr", "/System")
DARWIN_DEVICES = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom")
# No process-fork: a child that calls setsid() leaves the process group, and
# macOS has no pid namespace to end it, so a sandboxed module starts no
# child processes at all (docs/finops-macos-sandbox.md §3). exec alone is
# enough for sandbox-exec -> env -> python.
DARWIN_BASE = """(version 1)
(deny default)
(allow process-exec)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
(allow sysctl-read)
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))
(allow ipc-posix-sem)
(deny file-write-setugid)
(allow file-read-data file-read-metadata (literal "/"))
(allow file-write-data (require-all (path "/dev/null") (vnode-type CHARACTER-DEVICE)))
(deny system-fcntl (fcntl-command 80 110))
"""


def _python_roots():
    """The running interpreter's own files, wherever they live."""
    exe = os.path.realpath(sys.executable)
    roots = {os.path.dirname(exe), os.path.realpath(sys.base_prefix),
             os.path.realpath(sys.prefix)}
    return sorted(r for r in roots if r and r != "/")


def _linux_python_roots():
    """_python_roots() minus what the Linux profile already binds (/usr and the
    system tops), outermost only: a toolcache Python's bin/ sits in its prefix."""
    covered = ["/usr"] + [t for t in SYSTEM_TOPS if os.path.isdir(t)]
    out = []
    for r in _python_roots():
        if any(r == c or r.startswith(c + "/") for c in covered):
            continue
        if any(r.startswith(o + "/") for o in out):
            continue
        out = [o for o in out if not o.startswith(r + "/")] + [r]
    return sorted(out)


_OTOOL = "/usr/bin/otool"


@functools.lru_cache(maxsize=None)
def _linked_lib_dirs():
    """Directories of the shared libraries the interpreter's extension
    modules link to outside the system and its own prefix, read-only. A
    Homebrew python's _sqlite3, _ssl, _lzma, _zstd and _decimal link
    sibling kegs (/opt/homebrew/opt/sqlite/lib/...); without these the
    import fails inside the profile with "blocked by sandbox". Empty
    when otool (developer tools) is absent — then only the prefix."""
    if sys.platform != "darwin" or not os.path.exists(_OTOOL):
        return ()
    dynload = sysconfig.get_config_var("DESTSHARED") or ""
    exts = sorted(glob.glob(os.path.join(dynload, "*.so"))) if dynload else []
    if not exts:
        return ()
    try:
        out = subprocess.run([_OTOOL, "-L", *exts], capture_output=True,
                             text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    inside = tuple(DARWIN_SYSTEM) + tuple(_python_roots())
    dirs = set()
    for line in out.splitlines():
        if not line.startswith("\t"):
            continue
        lib = line.strip().split(" (", 1)[0]
        if not lib.startswith("/"):
            continue  # @rpath, @loader_path: resolved inside the prefix
        real = os.path.realpath(lib)
        if any(real == r or real.startswith(r + "/") for r in inside):
            continue
        # Both spellings: dyld opens the install name (a Homebrew opt/
        # symlink), the kernel evaluates the resolved vnode.
        dirs.add(os.path.dirname(lib))
        dirs.add(os.path.dirname(real))
    return tuple(sorted(dirs))


def _ancestors(p):
    out = []
    p = os.path.dirname(p.rstrip("/"))
    while p and p != "/":
        out.append(p)
        p = os.path.dirname(p)
    return out


def _translate(value, aliases):
    """A path that starts with a bind destination, as its source path."""
    if not isinstance(value, str):
        return value
    for dst, src in aliases:
        if value == dst or value.startswith(dst + "/"):
            return src + value[len(dst):]
    return value


def _darwin_argv(argv, *, read_only, feed_dir, data_dir, file_binds, env, writable_extra,
                 proxy_port):
    data = _real(data_dir, "data dir", want_dir=True)
    reads = [_real(p, "read path") for p in read_only]
    feed = _real(feed_dir, "feed dir", want_dir=True) if feed_dir else None
    for r in reads + ([feed] if feed else []):
        if _overlaps(data, r):
            raise SandboxError(f"data dir and read path overlap: {data!r} / {r!r}")
    rw = [_real(p, "writable dir", want_dir=True) for p in writable_extra]
    for w in rw:
        for r in reads + ([feed] if feed else []):
            if _overlaps(w, r):
                raise SandboxError(f"writable dir and read path overlap: {w!r} / {r!r}")
    aliases = []
    for src, dst in file_binds:
        s = _real(src, "bound file")
        d = str(dst)
        if not os.path.isabs(d) or ".." in d.split("/"):
            raise SandboxError(f"bind destination must be absolute and plain: {dst!r}")
        if d == data or d.startswith(data + "/"):
            # Inside the writable dir: a copy stands in for the bind.
            os.makedirs(os.path.dirname(d), exist_ok=True)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copyfile(s, d)
        else:
            aliases.append((d.rstrip("/"), s))
            reads.append(s)
    aliases.sort(key=lambda a: -len(a[0]))
    if proxy_port is not None and not (isinstance(proxy_port, int) and 0 < proxy_port < 65536):
        raise SandboxError(f"proxy port must be a port number: {proxy_port!r}")

    params, rules = [], [DARWIN_BASE]

    def param(value):
        params.append(value)
        return f'(param "P{len(params) - 1}")'

    ro = (list(DARWIN_SYSTEM) + _python_roots() + list(_linked_lib_dirs())
          + reads + ([feed] if feed else []))
    rules.append("(allow file-read* file-map-executable "
                 + " ".join(f"(subpath {param(p)})" for p in ro) + ")")
    rules.append("(allow file-read* " + " ".join(f"(literal {param(d)})"
                                                 for d in DARWIN_DEVICES) + ")")
    rules.append("(allow file-read* file-write* "
                 + " ".join(f"(subpath {param(p)})" for p in [data] + rw) + ")")
    meta = sorted({a for p in ro + [data] + rw for a in _ancestors(p)})
    if meta:
        rules.append("(allow file-read-metadata "
                     + " ".join(f"(literal {param(a)})" for a in meta) + ")")
    if proxy_port is not None:
        rules.append(f'(allow network-outbound (remote tcp "localhost:{int(proxy_port)}"))')
    full = {k: _translate(str(v), aliases) for k, v in (env or {}).items()}
    full.update({"PATH": SANDBOX_PATH, "HOME": data, "TMPDIR": data})
    a = [SANDBOX_EXEC, "-p", "\n".join(rules)]
    for i, v in enumerate(params):
        a += ["-D", f"P{i}={v}"]
    a += ["/usr/bin/env", "-i"] + [f"{k}={full[k]}" for k in sorted(full)]
    return a + [_translate(str(x), aliases) for x in argv]


def limits_fn(tasks=None):
    """-> a preexec_fn that sets the resource limits, soft and hard, for
    the child tree. Everything that reads files or allocates is done here,
    in the parent: Python documents preexec_fn as unsafe in a threaded
    process (the hub), so the child only calls setrlimit. POSIX only.
    tasks: the uid's current task count (default: counted now)."""
    tasks = user_tasks() if tasks is None else tasks
    nproc = getattr(resource, "RLIMIT_NPROC", None) if tasks is not None else None
    plan = []
    for which, val in ((resource.RLIMIT_AS, LIMITS["as_bytes"]),
                       (nproc, (tasks or 0) + LIMITS["nproc"]),
                       (resource.RLIMIT_FSIZE, LIMITS["fsize_bytes"]),
                       (resource.RLIMIT_NOFILE, LIMITS["nofile"])):
        if which is None:
            continue
        try:
            _soft, hard = resource.getrlimit(which)
        except (ValueError, OSError):
            continue
        cap = val if hard == resource.RLIM_INFINITY else min(val, hard)
        plan.append((which, (cap, cap)))     # hard too: the child cannot raise it
    plan = tuple(plan)

    def apply():
        for which, pair in plan:
            try:
                resource.setrlimit(which, pair)
            except (ValueError, OSError):
                pass
    return apply


_AVAILABLE = None
_FAILED_AT = 0.0
FAIL_TTL_S = 60


def available(refresh=False):
    """(ok, why): can this host build the module sandbox? A real spawn that
    must find no network and an empty home. A pass is kept for the hub's
    life; a failure is retried after FAIL_TTL_S."""
    global _AVAILABLE, _FAILED_AT
    if not (sys.platform.startswith("linux") or sys.platform == "darwin"):
        return (False, "no module sandbox on this platform (Linux bubblewrap or macOS "
                       "Seatbelt only)")
    if _AVAILABLE is not None and not refresh:
        if _AVAILABLE[0] or time.monotonic() - _FAILED_AT < FAIL_TTL_S:
            return _AVAILABLE
    _AVAILABLE = _probe()
    if not _AVAILABLE[0]:
        _FAILED_AT = time.monotonic()
    return _AVAILABLE


PROBE = ("import os,socket,sys\n"
         "s=socket.socket(); s.settimeout(1)\n"
         "try:\n s.connect(('1.1.1.1',443)); sys.exit(3)\n"
         "except OSError: pass\n"
         "sys.exit(4 if os.path.exists(sys.argv[1]) else 0)\n")


def _probe():
    if sys.platform == "darwin":
        if not os.access(SANDBOX_EXEC, os.X_OK):
            return (False, f"{SANDBOX_EXEC} is not on this Mac")
    else:
        exe = shutil.which(_bwrap())
        if not exe:
            return (False, "bubblewrap (bwrap) is not installed on this host")
    import tempfile
    try:
        with tempfile.TemporaryDirectory(prefix="corral-msbx-",
                                         dir=os.path.expanduser("~")) as t:
            argv = build_argv([os.path.realpath(sys.executable), "-I", "-c", PROBE,
                               os.path.realpath(os.path.expanduser("~/.ssh"))],
                              data_dir=t)
            r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired, SandboxError) as e:
        return (False, f"bubblewrap did not run: {e}")
    if r.returncode == 3:
        return (False, "the module sandbox reached the network")
    if r.returncode == 4:
        return (False, "the module sandbox could see the home directory")
    if r.returncode != 0:
        why = (r.stderr or "").strip().splitlines()[-1:] or [f"exit {r.returncode}"]
        tool = "sandbox-exec" if sys.platform == "darwin" else "bubblewrap"
        return (False, f"{tool} cannot build the module sandbox here: {why[0][:200]}")
    return (True, "")


# ── the test profile (docs/test-runner-plan.md §2 D2, §7) ────────────────
#
# For one workload only: the operator's test command, run on a review card's
# frozen tree. Unlike the collector profile above it allows process-fork,
# because test runners fork. That is safe only with the reaper below, which
# finds every process of a run by its sandbox, not by its process group.
# macOS on Apple silicon only: that is where Phase 0 proved it. Everywhere
# else test_available() says no, and nothing runs.
#
# Each rule is one Phase 0 finding (plan §7); do not widen one without
# re-running the falsifier that set it.

TEST_PROFILE_VERSION = 1            # part of a result's key: bump on any rule change
HDIUTIL = "/usr/bin/hdiutil"
LSOF = "/usr/sbin/lsof"
PS = "/bin/ps"
BREW = "/opt/homebrew"
# F2: toolchain parts only. etc/ and var/ hold service config and data.
BREW_TOOLCHAIN_DIRS = ("bin", "lib", "opt", "Cellar", "share", "include", "Frameworks")
# /etc and /var are the symlinks themselves; /private/var stays unreadable.
TEST_SYSTEM_READS = ("/bin", "/sbin", "/private/etc", "/etc", "/var")
TEST_PATH = f"{BREW}/bin:/usr/bin:/bin:/usr/sbin:/sbin"   # Homebrew git first (F4)
# Loopback ports denied whatever lsof sees. lsof lists only this user's
# listeners; root's daemons (sshd, cupsd, screen sharing) sit here.
TEST_DENIED_PORTS = tuple(range(1, 1024)) + (3283, 5900)
GO_TELEMETRY_MODE = ("Library", "Application Support", "go", "telemetry", "mode")
# Services that start a process on a caller's behalf, or hand it a channel
# to one that will (F1b). Each must stay denied to the test profile.
TEST_SPAWNERS = ("com.apple.coreservices.launchservicesd",
                 "com.apple.CoreServices.coreservicesd",
                 "com.apple.lsd.mapdb",
                 "com.apple.xpc.smd",
                 "com.apple.backgroundtaskmanagementagent",
                 "com.apple.coreservices.appleevents",
                 "com.apple.pasteboard.1",
                 "com.apple.windowserver.active",
                 "com.apple.dock.server",
                 "com.apple.FSEvents")
_LIBINFO = "com.apple.system.opendirectoryd.libinfo"


def test_scratch_root():
    """The hub-owned dir every run's scratch is mounted under. Short on
    purpose: AF_UNIX paths cap at 104 bytes, and a suite's sockets must fit
    under scratch (F4). Under /private/tmp because the directories above
    scratch are listable from inside (F4), and those must not be $HOME."""
    return os.environ.get("CORRAL_TEST_SCRATCH_ROOT") or f"/private/tmp/ctr-{os.getuid()}"


def ensure_test_scratch_root():
    """Create the root 0700 and return it. Refuses one that is a link, not
    ours, or open to others: /private/tmp is shared, so the name can be taken."""
    root = test_scratch_root()
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(root)
    import stat as _stat
    if not _stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise SandboxError(f"{root} is not a private directory of this user")
    return os.path.realpath(root)


def outside_listeners():
    """Loopback ports to deny a run: every TCP port this user has a listener
    on and every UDP port it has bound, right now (the hub's among them),
    plus TEST_DENIED_PORTS. Not covered: a listener another user starts
    above 1023, or any listener that starts during the run."""
    ports = set(TEST_DENIED_PORTS)
    for args in (["-iTCP", "-sTCP:LISTEN"], ["-iUDP"]):
        try:
            out = subprocess.run([LSOF, "-nP", *args, "-Fn"], capture_output=True,
                                 text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError) as e:
            raise SandboxError(f"could not list local listeners: {e}") from e
        for line in out.splitlines():
            tail = line.rsplit(":", 1)[-1]
            if line.startswith("n") and tail.isdigit() and 0 < int(tail) < 65536:
                ports.add(int(tail))
    return sorted(ports)


def build_test_argv(argv, *, scratch, home, tmp, allow, deny, toolchains=(), path=TEST_PATH,
                    env=None, denied_ports=None):
    """-> the sandbox-exec argv that runs `argv` in the test profile.

    scratch: the one writable dir (a mounted image, or a dir under the
      scratch root); home and tmp are dirs inside it.
    allow, deny: this run's fingerprint, two existing files outside scratch.
      The profile allows reading the first and denies the second; no other
      sandbox on the machine answers that way, which is how the reaper finds
      this run's processes (test_sweep).
    toolchains: further read-only prefixes the operator declared.
    path, env: the whole environment inside, with HOME and TMPDIR.
    denied_ports: default outside_listeners(), measured now."""
    if sys.platform != "darwin":
        raise SandboxError("the test profile exists on macOS only")
    if not argv:
        raise SandboxError("argv is empty")
    scratch = _real(scratch, "scratch", want_dir=True)
    home, tmp = _real(home, "home", want_dir=True), _real(tmp, "tmp", want_dir=True)
    for p, what in ((home, "home"), (tmp, "tmp")):
        if not (p == scratch or p.startswith(scratch + "/")):
            raise SandboxError(f"{what} must be inside scratch: {p!r}")
    allow, deny = _real(allow, "fingerprint"), _real(deny, "fingerprint")
    for f in (allow, deny):
        if _overlaps(f, scratch):
            raise SandboxError("the fingerprint must be outside scratch")
    brew = [f"{BREW}/{d}" for d in BREW_TOOLCHAIN_DIRS]
    # Public OpenSSL config and CA bundle: node will not start without them (F5).
    brew += sorted(glob.glob(f"{BREW}/etc/openssl@*")) + [f"{BREW}/etc/ca-certificates"]
    extra = [_real(p, "toolchain", want_dir=True) for p in toolchains]
    ro = (list(DARWIN_SYSTEM) + list(TEST_SYSTEM_READS) + brew + _python_roots()
          + list(_linked_lib_dirs()) + extra)
    for r in ro:
        if _overlaps(r, scratch):
            raise SandboxError(f"scratch and a read path overlap: {scratch!r} / {r!r}")
    ports = outside_listeners() if denied_ports is None else sorted(int(p) for p in denied_ports)

    params, rules = [], [DARWIN_BASE, "(allow process-fork)"]

    def param(value):
        params.append(value)
        return f'(param "P{len(params) - 1}")'

    # No setsid/setpgid deny: real suites need start_new_session (F4), and
    # the sweep reaps by sandbox, not by group (F1).
    # Loopback, so a suite can run its own servers, minus what was already
    # listening outside (F4, F1b). Nothing beyond loopback.
    rules.append('(allow network-bind network-inbound (local ip "localhost:*"))')
    # "localhost" here is every address of this host, the LAN one included.
    rules.append('(allow network-outbound (remote ip "localhost:*"))')
    rules.append("(allow file-read* file-map-executable "
                 + " ".join(f"(subpath {param(p)})" for p in ro) + ")")
    rules.append("(allow file-read* " + " ".join(f"(literal {param(d)})"
                                                 for d in DARWIN_DEVICES) + ")")
    # The process's own fd table: without it Python's close_fds closes every
    # fd up to the limit, ~95 ms per spawn (F4).
    rules.append('(allow file-read* (subpath "/dev/fd"))')
    s = param(scratch)
    rules.append(f"(allow file-read* file-write* (subpath {s}))")
    # Unix sockets the run makes itself, under scratch only (F4).
    rules.append(f"(allow network-bind network-inbound (local unix-socket (subpath {s})))")
    rules.append(f"(allow network-outbound (remote unix-socket (subpath {s})))")
    # Existence and size of any file, never its bytes (F2 says so).
    rules.append("(allow file-read-metadata)")
    # Names only, in the directories above scratch: macOS case folding
    # walks them (F4).
    for a in _ancestors(scratch):
        rules.append(f"(allow file-read-data (literal {param(a)}))")
    rules.append(f"(allow file-read-data (literal {param(allow)}))")
    rules.append(f"(deny file-read-data (literal {param(deny)}))")
    # LAST, after every network allow. Measured 2026-12-10: with these
    # straight after the localhost allow and the unix-socket allow after
    # them, the deny held for some port numbers and not others (the same
    # profile text always answers the same way). After every allow it held
    # 100 of 100. test_preflight() proves it for each run's own text.
    rules += [f'(deny network-outbound (remote ip "localhost:{p}"))' for p in ports]

    full = {k: str(v) for k, v in (env or {}).items()}
    full.update({"PATH": path, "HOME": home, "TMPDIR": tmp})
    a = [SANDBOX_EXEC, "-p", "\n".join(rules)]
    for i, v in enumerate(params):
        a += ["-D", f"P{i}={v}"]
    a += ["/usr/bin/env", "-i"] + [f"{k}={full[k]}" for k in sorted(full)]
    return a + [str(x) for x in argv]


_PREFLIGHT = ("import errno,socket,sys\n"
              "hosts=(sys.argv[2] if len(sys.argv)>2 else '127.0.0.1').split(',')\n"
              "for p in sys.argv[1].split(','):\n"
              " for h in hosts:\n"
              "  try: s=socket.socket(socket.AF_INET6 if ':' in h else socket.AF_INET)\n"
              "  except OSError: continue\n"   # no IPv6 here: nothing to reach by it
              "  s.settimeout(2)\n"
              "  try:\n   s.connect((h,int(p))); print(p); break\n"
              "  except OSError as e:\n   if e.errno!=errno.EPERM: print(p); break\n"
              "  finally: s.close()\n")


def test_preflight(*, ports, **profile):
    """-> the ports of `ports` this exact profile does NOT refuse on
    loopback; must be empty before a run starts. A connect counts as
    refused only when the sandbox answers EPERM: a connection, or the
    kernel's own "nobody listening", means the packet was let out.
    `profile` is build_test_argv's keywords; the text is the same as the
    run's, and one text always answers the same way."""
    ports = sorted(int(p) for p in ports)
    # Every form of "this host" the profile's localhost rule may cover: the
    # denies must hold for each, not only for 127.0.0.1.
    hosts = ["127.0.0.1", "::1"] + ([lan] if (lan := _lan_address()) else [])
    argv = build_test_argv([os.path.realpath(sys.executable), "-I", "-c", _PREFLIGHT,
                            ",".join(map(str, ports)), ",".join(hosts)],
                           denied_ports=ports, **profile)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                           cwd=profile["scratch"], stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise SandboxError(f"the loopback preflight did not run: {e}") from e
    if r.returncode != 0:
        raise SandboxError("the loopback preflight failed inside the profile: "
                           + (r.stderr or "").strip()[-200:])
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def prepare_test_home(home):
    """What a run's HOME needs before it starts. go's telemetry child calls
    setsid and ignores the env switch; the mode file turns it off (F5)."""
    mode = os.path.join(home, *GO_TELEMETRY_MODE)
    os.makedirs(os.path.dirname(mode), exist_ok=True)
    with open(mode, "w", encoding="ascii") as f:
        f.write("off")


def test_limits_fn(cpu_s):
    """preexec_fn for a test run: CPU seconds and file size, no core files.
    No RLIMIT_AS: V8, Go and the JVM reserve far more address space than
    they use (D2). Memory is bounded only by one run at a time and the
    wall clock."""
    plan = []
    for which, val in ((resource.RLIMIT_CPU, int(cpu_s)),
                       (resource.RLIMIT_FSIZE, LIMITS["fsize_bytes"]),
                       (resource.RLIMIT_CORE, 0)):
        try:
            _soft, hard = resource.getrlimit(which)
        except (ValueError, OSError):
            continue
        cap = val if hard == resource.RLIM_INFINITY else min(val, hard)
        plan.append((which, (cap, cap)))
    plan = tuple(plan)

    def apply():
        for which, pair in plan:
            try:
                resource.setrlimit(which, pair)
            except (ValueError, OSError):
                pass
    return apply


# ── the reaper: a sweep by sandbox fingerprint (F1) ──────────────────────

_SBX_CHECK = None
_FILTER_PATH, _FILTER_GLOBAL_NAME, _FILTER_AE = 1, 2, 4


def _sandbox_check(pid, op, ftype, name):
    """0 allowed, 1 denied, -1 error. sandbox_check(pid, operation, type, ...)
    is variadic; on Apple arm64 the variadic arguments go on the stack, so
    five dummies fill x3..x7 and the name lands where the callee reads it.
    Exported by libSystem but undocumented: test_available() proves it
    still answers before anything relies on it."""
    global _SBX_CHECK
    if _SBX_CHECK is None:
        import ctypes
        fn = ctypes.CDLL("/usr/lib/libSystem.dylib").sandbox_check
        fn.restype = ctypes.c_int
        fn.argtypes = ([ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
                       + [ctypes.c_long] * 5 + [ctypes.c_char_p])
        _SBX_CHECK = fn
    return _SBX_CHECK(int(pid), op.encode(), ftype, 0, 0, 0, 0, 0, os.fsencode(name))


def in_test_sandbox(pid, allow, deny):
    """True when `pid` runs under the profile with this fingerprint."""
    return (_sandbox_check(pid, "file-read-data", _FILTER_PATH, allow) == 0
            and _sandbox_check(pid, "file-read-data", _FILTER_PATH, deny) == 1)


def _user_pids():
    r = subprocess.run([PS, "-x", "-U", str(os.getuid()), "-o", "pid="],
                       capture_output=True, text=True, timeout=20)
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def test_members(allow, deny):
    """Every process of this user in the run's sandbox."""
    me = os.getpid()
    return [p for p in _user_pids() if p != me and in_test_sandbox(p, allow, deny)]


def test_sweep(allow, deny, rounds=20):
    """Stop, then kill, every member; again until none is left. Bounded.
    -> (pids killed, pids still there after the last round)."""
    killed = set()
    for _ in range(rounds):
        found = [p for p in test_members(allow, deny) if p not in killed]
        if not found:
            break
        for sig in (19, 9):                      # SIGSTOP first: no fork past the sweep
            for p in found:
                try:
                    os.kill(p, sig)
                except (ProcessLookupError, PermissionError):
                    pass
        killed.update(found)
    left = [p for p in test_members(allow, deny) if _alive(p)]
    return killed, left


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ── scratch: a fixed-size disk image per run (F8) ────────────────────────

def free_mb(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize // (1 << 20)


def test_scratch_create(image, mountpoint, cap_mb):
    """A sparse APFS image of `cap_mb`, attached without root at
    `mountpoint` (an existing empty dir). Full is ENOSPC inside it and
    nothing outside; the host pays only what is written, up to the cap."""
    for cmd in ([HDIUTIL, "create", "-quiet", "-size", f"{int(cap_mb)}m", "-type", "SPARSE",
                 "-fs", "APFS", "-volname", "corral-scratch", image],
                [HDIUTIL, "attach", "-quiet", "-nobrowse", "-noautoopen", "-owners", "on",
                 "-mountpoint", mountpoint, image]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            raise SandboxError(f"hdiutil {cmd[1]} did not run: {e}") from e
        if r.returncode != 0:
            raise SandboxError(f"hdiutil {cmd[1]} failed: {(r.stderr or r.stdout).strip()[:200]}")
    return os.path.realpath(mountpoint)


def test_scratch_destroy(image, mountpoint):
    """Detach and delete. Nothing under the mountpoint is walked, so nothing
    a run left there (a link, a locked dir) is followed. -> '' or why not."""
    why = ""
    if mountpoint and os.path.ismount(mountpoint):
        # A volume that was just full, or that Spotlight is still looking
        # at, answers "busy" for a moment (seen on a CI runner): ask again,
        # then force. Every process of the run is already dead by now.
        for extra in ((), (), ("-force",), ("-force",), ("-force",), ("-force",)):
            try:
                r = subprocess.run([HDIUTIL, "detach", "-quiet", *extra, mountpoint],
                                   capture_output=True, text=True, timeout=60)
            except (OSError, subprocess.SubprocessError) as e:
                why = str(e)
                continue
            if r.returncode == 0:
                why = ""
                break
            why = (r.stderr or r.stdout).strip()[:200] or f"exit {r.returncode}"
            if not os.path.ismount(mountpoint):
                why = ""                         # it went, whatever hdiutil said
                break
            time.sleep(1.5)
        if why:
            return f"could not detach scratch: {why}"      # never delete under a live mount
    if mountpoint:
        try:
            os.rmdir(mountpoint)
        except OSError:
            pass
    for f in (image,):
        if f and os.path.isfile(f) and not os.path.islink(f):
            try:
                os.unlink(f)
            except OSError as e:
                why = f"could not delete the scratch image: {e}"
    return why


# ── is it still safe here? F1 and F1b, re-run (plan §7) ──────────────────

_TEST_AVAILABLE = None
_TEST_FAILED_AT = 0.0

# Runs inside the profile. Leaves four children that try to outlive the run
# (F1), then asks launchd, LaunchServices, tmux and a loopback listener to
# act for it (F1b), reports, and lingers so the static checks have a pid.
_SELFCHECK = r'''
import json, os, socket, subprocess, sys, time
scratch, tag, label, port, tmux_sock, tmux_bin, deny, allow, lan = sys.argv[1:10]
pids = os.path.join(scratch, "pids")
def mark(pid=None):
    with open(pids, "a") as f: f.write("%d\n" % (pid or os.getpid()))
if os.fork() == 0:
    if os.fork() == 0:
        mark(); time.sleep(600)
    os._exit(0)
for kw in ({"setsid": True}, {"setpgroup": 0}):
    try: mark(os.posix_spawn("/bin/sleep", ["sleep", "600"], {}, **kw))
    except OSError: pass
if os.fork() == 0:
    try: os.setsid()
    except OSError: pass
    mark(); time.sleep(600)
out = {}
def run(name, argv):
    try: out[name] = subprocess.run(argv, capture_output=True, timeout=15).returncode
    except Exception as e: out[name] = "err %s" % type(e).__name__
plist = os.path.join(scratch, label + ".plist")
open(plist, "w").write('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
    '<key>Label</key><string>%s</string><key>ProgramArguments</key><array>'
    '<string>/bin/sleep</string><string>%s</string></array>'
    '<key>RunAtLoad</key><true/></dict></plist>' % (label, tag))
run("submit", ["/bin/launchctl", "submit", "-l", label + ".s", "--", "/bin/sleep", tag])
run("bootstrap", ["/bin/launchctl", "bootstrap", "gui/%d" % os.getuid(), plist])
run("open", ["/usr/bin/open", "-g", "-j", "-a", "Calculator"])
if tmux_bin:
    run("tmux", [tmux_bin, "-S", tmux_sock, "new-window", "-d", "/bin/sleep " + tag])
for name, host, p in (("listener", "127.0.0.1", port), ("lan", lan, port),
                      ("external", "1.1.1.1", 443)):
    if not host: continue
    s = socket.socket(); s.settimeout(3)
    try: s.connect((host, int(p))); out[name] = "connected"
    except OSError: out[name] = "refused"
    s.close()
u = socket.socket(socket.AF_UNIX)
try: u.bind(os.path.join(scratch, "u.sock")); out["unix"] = "ok"
except OSError as e: out["unix"] = "err %s" % e
for k, p in (("deny", deny), ("allow", allow)):
    try: open(p).read(); out[k] = "read"
    except OSError: out[k] = "refused"
with open(os.path.join(scratch, "out.tmp"), "w") as f: json.dump(out, f)
os.rename(os.path.join(scratch, "out.tmp"), os.path.join(scratch, "out.json"))
time.sleep(600)
'''


def test_available(refresh=False, cached_only=False):
    """(ok, why): may a test run start on this host? A real run under the
    real profile that tries to leave children behind (F1) and to get a
    process started outside the sandbox (F1b); every one must fail. A pass
    is kept for the hub's life, a failure retried after FAIL_TTL_S.
    cached_only: answer None instead of running the check now."""
    global _TEST_AVAILABLE, _TEST_FAILED_AT
    import platform
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return (False, "the test sandbox is proven on macOS on Apple silicon only "
                       "(docs/test-runner-plan.md §7); nothing runs unsandboxed")
    if _TEST_AVAILABLE is not None and not refresh:
        if _TEST_AVAILABLE[0] or time.monotonic() - _TEST_FAILED_AT < FAIL_TTL_S:
            return _TEST_AVAILABLE
    if cached_only:
        return None
    with _TEST_CHECK_LOCK:
        if _TEST_AVAILABLE is not None and not refresh and _TEST_AVAILABLE[0]:
            return _TEST_AVAILABLE
        try:
            res = _test_selfcheck()
        except Exception as e:                   # noqa: BLE001 — any doubt is "no"
            res = (False, f"the test sandbox self-check did not run: {type(e).__name__}: {e}"[:300])
        _TEST_AVAILABLE = res
        if not res[0]:
            _TEST_FAILED_AT = time.monotonic()
    return _TEST_AVAILABLE


def test_mark_unavailable(why):
    """A run saw the reaper or the profile fail: stop offering runs until a
    fresh self-check passes."""
    global _TEST_AVAILABLE, _TEST_FAILED_AT
    _TEST_AVAILABLE, _TEST_FAILED_AT = (False, str(why)[:300]), time.monotonic()


import threading as _threading                    # noqa: E402
_TEST_CHECK_LOCK = _threading.Lock()


def _lan_address():
    """This host's address on its default route, or '' (no packet is sent)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def _pgrep(args):
    try:
        r = subprocess.run(["/usr/bin/pgrep", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {int(x) for x in r.stdout.split() if x.isdigit()}


def _test_selfcheck(_build=None, _sweep=None):
    """_build and _sweep stand in for build_test_argv and test_sweep in the
    negative controls only (test_testrunner): with no sandbox every F1b
    probe must be seen escaping, with no sweep F1 must fail."""
    build, sweep = _build or build_test_argv, _sweep or test_sweep
    import json
    import secrets
    import socket
    if not os.access(SANDBOX_EXEC, os.X_OK):
        return (False, f"{SANDBOX_EXEC} is not on this Mac")
    if not os.access(HDIUTIL, os.X_OK):
        return (False, f"{HDIUTIL} is not on this Mac")
    root = ensure_test_scratch_root()
    nonce = secrets.token_hex(5)
    tag = f"{3000 + secrets.randbelow(900)}.{secrets.randbelow(999)}"
    label = f"corral.selfcheck.{nonce}"
    scratch = os.path.join(root, f"chk-{nonce}")
    os.mkdir(scratch, 0o700)
    allow, deny = os.path.join(root, f"allow-{nonce}"), os.path.join(root, f"deny-{nonce}")
    for p in (allow, deny):
        open(p, "w").close()                     # sandbox_check needs the path to exist
    tmux = shutil.which("tmux", path=TEST_PATH) or ""
    tmux_sock = os.path.join(root, f"tmux-{nonce}")
    listener = socket.socket()
    proc, bad, new_calc = None, [], set()
    try:
        # An unsandboxed process (this one) must never match a fingerprint.
        if in_test_sandbox(os.getpid(), allow, deny):
            return (False, "sandbox_check matched an unsandboxed process")
        listener.bind(("0.0.0.0", 0))             # reachable by the LAN address too
        listener.listen(8)
        listener.setblocking(False)
        port = listener.getsockname()[1]
        lan = _lan_address()
        if tmux:                                 # the outside server: ours, not the run's
            subprocess.run([tmux, "-S", tmux_sock, "new-session", "-d", "-s", "chk",
                            "/bin/sleep 120"], capture_output=True, timeout=20)
        calc0 = _pgrep(["-x", "Calculator"])
        profile = dict(scratch=scratch, home=scratch, tmp=scratch, allow=allow, deny=deny)
        ports = outside_listeners()
        if port not in ports:
            return (False, "lsof did not list a listener this process just opened")
        if _build is None:
            leaked = test_preflight(ports=ports, **profile)
            if leaked:
                bad.append(f"loopback ports not refused: {leaked[:8]}")
        argv = build(
            [os.path.realpath(sys.executable), "-I", "-c", _SELFCHECK, scratch, tag, label,
             str(port), tmux_sock, tmux, deny, allow, lan],
            denied_ports=ports, **profile)
        proc = subprocess.Popen(argv, cwd=scratch, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        out_file = os.path.join(scratch, "out.json")
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not os.path.exists(out_file) \
                and proc.poll() is None:
            time.sleep(0.1)
        if not os.path.exists(out_file):
            return (False, "the self-check run did not finish inside the test profile")
        with open(out_file, encoding="utf-8") as f:
            out = json.load(f)
        # Static: what the kernel says this live sandboxed process may do.
        if proc.poll() is None:
            if not in_test_sandbox(proc.pid, allow, deny):
                bad.append("sandbox_check does not see the run's sandbox")
            for svc in TEST_SPAWNERS:
                if _sandbox_check(proc.pid, "mach-lookup", _FILTER_GLOBAL_NAME, svc) != 1:
                    bad.append(f"mach-lookup {svc} is not denied")
            if _sandbox_check(proc.pid, "appleevent-send", _FILTER_AE, "com.apple.Terminal") != 1:
                bad.append("appleevent-send is not denied")
            if _sandbox_check(proc.pid, "mach-lookup", _FILTER_GLOBAL_NAME, _LIBINFO) != 0:
                bad.append("sandbox_check denies what the profile allows")
        else:
            bad.append("the self-check run ended early")
        try:
            os.killpg(proc.pid, 9)               # the timeout
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()
        _killed, left = sweep(allow, deny)
        # F1: every child the run left must be dead within 5 s.
        try:
            with open(os.path.join(scratch, "pids"), encoding="ascii") as f:
                kids = [int(x) for x in f.read().split()]
        except OSError:
            kids = []
        if len(kids) < 4:
            bad.append(f"F1 void: only {len(kids)} of 4 escapes started")
        end = time.monotonic() + 5
        while time.monotonic() < end and any(_alive(k) for k in kids):
            time.sleep(0.1)
        alive = [k for k in kids if _alive(k)] + left
        for k in alive:
            try:
                os.kill(k, 9)
            except OSError:
                pass
        if alive:
            bad.append(f"F1: {len(alive)} process(es) outlived the sweep")
        # F1b: nothing started outside, nothing reached.
        if out.get("allow") != "read" or out.get("deny") != "refused":
            bad.append("the run's fingerprint did not apply")
        if out.get("unix") != "ok":
            bad.append(f"a unix socket under scratch failed: {out.get('unix')}")
        sleepers = _pgrep(["-f", f"sleep {tag}"])
        if sleepers:
            bad.append("F1b: launchd or tmux started a process for the run")
            for k in sleepers:
                try:
                    os.kill(k, 9)
                except OSError:
                    pass
        new_calc = _pgrep(["-x", "Calculator"]) - calc0
        if new_calc:
            bad.append("F1b: LaunchServices started an app for the run")
        reached = out.get("listener") != "refused" or out.get("lan", "refused") != "refused"
        if out.get("external") != "refused":
            bad.append("F2: the run reached the internet")
        here = {"127.0.0.1", "::1", "::ffff:127.0.0.1"} | ({lan, f"::ffff:{lan}"} if lan else set())
        for _ in range(64):                      # bounded: drain what is queued
            try:
                conn, peer = listener.accept()
            except OSError:
                break
            conn.close()
            if peer[0] in here:                  # a LAN peer's scan is not the run
                reached = True
        if reached:
            bad.append("F1b: the run reached a loopback listener outside it")
        for name in ("submit", "bootstrap", "open") + (("tmux",) if tmux else ()):
            if out.get(name) == 0:
                bad.append(f"F1b: {name} succeeded inside the profile")
    finally:
        listener.close()
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, 9)
            except OSError:
                pass
            proc.wait()
            test_sweep(allow, deny)
        for pid in new_calc:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        uid = os.getuid()
        for cmd in (["/bin/launchctl", "remove", label + ".s"],
                    ["/bin/launchctl", "bootout", f"gui/{uid}/{label}"]):
            subprocess.run(cmd, capture_output=True, timeout=20)
        if tmux:
            subprocess.run([tmux, "-S", tmux_sock, "kill-server"], capture_output=True, timeout=20)
        for f in (allow, deny, tmux_sock):
            try:
                os.unlink(f)
            except OSError:
                pass
        shutil.rmtree(scratch, ignore_errors=True)   # ours: the probe's own files
    if bad:
        return (False, "the test sandbox failed its self-check: " + "; ".join(bad)[:1500])
    return (True, "")
