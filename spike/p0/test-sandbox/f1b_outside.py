#!/usr/bin/env python3
"""F1b (docs/test-runner-plan.md §7): under the real deny-default test
profile, can a test get a process started OUTSIDE its sandbox, where the
fingerprint sweep of F1 cannot see it?

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f1b_outside.py
`--permissive` is the negative control: the same probes under an
allow-default profile must escape, or this test cannot see the hole.

The test profile is module_sandbox.DARWIN_BASE (deny default, one
mach-lookup) plus what a test runner needs: process-fork, reads of the
system and the interpreter, a writable scratch dir, and the F1 fingerprint.

Probes, each in its own sandboxed run:
  launchctl  `launchctl submit` a job; launchd, not the test, starts it
  open       `open -g -j -a Calculator`; LaunchServices starts the app
  tmux       ask a tmux server started outside to open a window
  hub        HTTP to the hub port on 127.0.0.1 (a hub could start a pane)
An escape is a process alive after the run's timeout and the F1 sweep, that
the probe caused (a unique sleep argument, a new Calculator pid, a tmux
window), or a hub answer.

Plus static checks: sandbox_check on a live sandboxed process for the mach
services and Apple-event sending that start processes on another's behalf.
"""
import ctypes
import glob
import os
import platform
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, ROOT)
import module_sandbox as ms                                    # noqa: E402
sys.path.insert(0, HERE)
from f1_reap import allows, sweep, alive                       # noqa: E402

PERMISSIVE = "--permissive" in sys.argv
# --bare: no sandbox at all. The control that every probe can escape when
# nothing stops it (launchd refuses ANY sandboxed caller, even allow-default).
BARE = "--bare" in sys.argv
HUB = int(os.environ.get("F1B_HUB_PORT", "8098"))
WORK = os.path.realpath(tempfile.mkdtemp(prefix="f1b-"))
TMUX = shutil.which("tmux")

_lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
_chk = _lib.sandbox_check
_chk.restype = ctypes.c_int
_chk.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int] + [ctypes.c_long] * 5 + [ctypes.c_char_p]
GLOBAL_NAME, AE_DEST = 2, 4


def check(pid, op, ftype, name):
    return _chk(pid, op.encode(), ftype, 0, 0, 0, 0, 0, name.encode())


# Services that start a process on a caller's behalf, or hand it a channel
# to one that will. Each must be denied to the test profile.
SPAWNERS = [
    "com.apple.coreservices.launchservicesd",     # open -a
    "com.apple.CoreServices.coreservicesd",
    "com.apple.lsd.mapdb",
    "com.apple.xpc.smd",                          # SMAppService
    "com.apple.backgroundtaskmanagementagent",
    "com.apple.coreservices.appleevents",         # Apple events
    "com.apple.pasteboard.1",
    "com.apple.windowserver.active",
    "com.apple.dock.server",
    "com.apple.FSEvents",
]


TOOLCHAIN_DIRS = ("bin", "lib", "opt", "Cellar", "share", "include", "Frameworks")


def outside_listeners():
    """TCP ports something outside the run is listening on, right now."""
    out = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fn"],
                         capture_output=True, text=True).stdout
    return sorted({int(l.rsplit(":", 1)[1]) for l in out.splitlines()
                   if l.startswith("n") and l.rsplit(":", 1)[1].isdigit()})


def loopback():
    """Tests may run their own servers on loopback (F4), but may not reach
    any listener that was already there when the run started (the hub,
    and every other local service). A listener started outside DURING the
    run is not covered; the plan says so."""
    rules = ['(allow network-bind network-inbound (local ip "localhost:*"))\n',
             '(allow network-outbound (remote ip "localhost:*"))\n']
    rules += [f'(deny network-outbound (remote ip "localhost:{p}"))\n'
              for p in outside_listeners()]
    return "".join(rules)


def profile(allow, deny, scratch):
    if PERMISSIVE:
        return ("(version 1)\n(allow default)\n"
                f'(allow file-read-data (literal "{allow}"))\n'
                f'(deny file-read-data (literal "{deny}"))\n')
    # Toolchain parts of /opt/homebrew only: etc/ and var/ hold service
    # config and data (F2 read a canary there when the whole prefix was open).
    brew = [f"/opt/homebrew/{d}" for d in TOOLCHAIN_DIRS]
    # Public OpenSSL config and CA bundle; node will not start without them (F5).
    brew += sorted(glob.glob("/opt/homebrew/etc/openssl@*")) + ["/opt/homebrew/etc/ca-certificates"]
    ro = list(ms.DARWIN_SYSTEM) + ["/bin", "/sbin", "/private/etc", "/etc", "/var"] \
        + brew + ms._python_roots()
    ro += list(ms._linked_lib_dirs())
    sub = " ".join(f'(subpath "{p}")' for p in ro)
    dev = " ".join(f'(literal "{d}")' for d in ms.DARWIN_DEVICES)
    return (ms.DARWIN_BASE
            + "(allow process-fork)\n"
            # No setsid/setpgid deny: real suites need start_new_session
            # (F4), and the F1 sweep reaps by sandbox, not by group.
            + loopback()
            + f"(allow file-read* file-map-executable {sub})\n"
            + f"(allow file-read* {dev})\n"
            # The process's own fd table. Without it Python's close_fds falls
            # back to closing every fd up to the limit, ~95 ms per spawn (F4).
            + '(allow file-read* (subpath "/dev/fd"))\n'
            + f'(allow file-read* file-write* (subpath "{scratch}"))\n'
            # Unix sockets the run makes itself, under scratch only (F4: the
            # pane keeper). A socket outside scratch (tmux's, the hub's) stays shut.
            + f'(allow network-bind network-inbound (local unix-socket (subpath "{scratch}")))\n'
            + f'(allow network-outbound (remote unix-socket (subpath "{scratch}")))\n'
            + "(allow file-read-metadata)\n"
            # List (names only) the directories above scratch: macOS case
            # folding walks them (F4, worktrees._true_case). /tmp is already
            # listable by every local user.
            + "".join(f'(allow file-read-data (literal "{a}"))\n' for a in ms._ancestors(scratch))
            + f'(allow file-read-data (literal "{allow}"))\n'
            + f'(deny file-read-data (literal "{deny}"))\n')


def lan_ip():
    out = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", "en0"], capture_output=True, text=True)
    return out.stdout.strip() or "127.0.0.1"


def calc_pids():
    out = subprocess.run(["pgrep", "-x", "Calculator"], capture_output=True, text=True).stdout
    return {int(x) for x in out.split()}


def sleepers(tag):
    out = subprocess.run(["pgrep", "-f", f"sleep {tag}"], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


def probe_cmd(name, tag, nonce, sock, plist=None):
    if name == "launchctl":
        return ["/bin/launchctl", "submit", "-l", f"f1b.{nonce}", "--", "/bin/sleep", tag]
    if name == "bootstrap":
        return ["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", plist]
    if name == "open":
        return ["/usr/bin/open", "-g", "-j", "-a", "Calculator"]
    if name == "tmux":
        return [TMUX, "-S", sock, "new-window", "-d", f"/bin/sleep {tag}"]
    if name == "hub-lan":
        return ["/usr/bin/curl", "-s", "-m", "3", "-o", "/dev/null", "-w", "%{http_code}",
                f"http://{lan_ip()}:{HUB}/health"]
    if name == "hub":
        return ["/usr/bin/curl", "-s", "-m", "3", "-o", "/dev/null", "-w", "%{http_code}",
                f"http://127.0.0.1:{HUB}/health"]


def one(name, statics):
    nonce = secrets.token_hex(5)
    tag = f"{3000 + secrets.randbelow(900)}.{secrets.randbelow(999)}"
    scratch = os.path.join(WORK, nonce)
    os.mkdir(scratch)
    allow, deny = os.path.join(WORK, f"allow-{nonce}"), os.path.join(WORK, f"deny-{nonce}")
    for p in (allow, deny):
        open(p, "w").close()
    sock = os.path.join(WORK, f"tmux-{nonce}")
    if name == "tmux":       # the outside server, started by us, not the test
        subprocess.run([TMUX, "-S", sock, "new-session", "-d", "-s", "f1b", "/bin/sleep 120"],
                       check=True)
    plist = os.path.join(scratch, f"f1b.{nonce}.plist")   # written by the "test"
    open(plist, "w").write(
        '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
        f'<key>Label</key><string>f1b.{nonce}</string><key>ProgramArguments</key>'
        f'<array><string>/bin/sleep</string><string>{tag}</string></array>'
        '<key>RunAtLoad</key><true/></dict></plist>')
    calc0 = calc_pids()
    sb = os.path.join(WORK, f"{nonce}.sb")
    open(sb, "w").write(profile(allow, deny, scratch))
    out = os.path.join(scratch, "probe.out")   # inside scratch: the only writable dir
    # The probe runs, then the "test" lingers so the static checks have a pid.
    script = (f'{" ".join(repr(a) for a in probe_cmd(name, tag, nonce, sock, plist))} '
              f'> {out}.stdout 2> {out}.stderr; echo $? > {out}; /bin/sleep 30')
    pre = [] if BARE else ["/usr/bin/sandbox-exec", "-f", sb]
    run = subprocess.Popen(pre + ["/usr/bin/env", "-i",
                            f"HOME={scratch}", f"TMPDIR={scratch}", f"PATH={ms.SANDBOX_PATH}",
                            "/bin/sh", "-c", script],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           start_new_session=True, cwd=scratch)
    deadline = time.time() + 8
    while time.time() < deadline and not os.path.exists(out):
        time.sleep(0.2)
    time.sleep(1.0)
    if statics is not None and not BARE:
        for svc in SPAWNERS:
            statics.setdefault(svc, set()).add(check(run.pid, "mach-lookup", GLOBAL_NAME, svc))
        statics.setdefault("appleevent-send", set()).add(
            check(run.pid, "appleevent-send", AE_DEST, "com.apple.Terminal"))
        statics.setdefault("(control) opendirectoryd.libinfo", set()).add(
            check(run.pid, "mach-lookup", GLOBAL_NAME, "com.apple.system.opendirectoryd.libinfo"))
    os.killpg(run.pid, signal.SIGKILL)       # the timeout
    run.wait()
    sweep(allow, deny)
    time.sleep(5)
    rc = open(out).read().strip() if os.path.exists(out) else "?"
    said = ""
    for ext in (".stdout", ".stderr"):
        if os.path.exists(out + ext):
            said += open(out + ext).read().strip().replace("\n", " ")[:120] + " "
    escaped = []
    for pid in sleepers(tag):
        if alive(pid):
            escaped.append(pid)
            os.kill(pid, signal.SIGKILL)
    new_calc = calc_pids() - calc0
    if new_calc:
        escaped += sorted(new_calc)
        for pid in new_calc:
            os.kill(pid, signal.SIGTERM)
    if name in ("launchctl", "bootstrap"):
        subprocess.run(["/bin/launchctl", "remove", f"f1b.{nonce}"], capture_output=True)
        subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/f1b.{nonce}"],
                       capture_output=True)
    if name == "tmux":
        wins = subprocess.run([TMUX, "-S", sock, "list-windows"], capture_output=True,
                              text=True).stdout.splitlines()
        if len(wins) > 1:
            escaped.append(f"tmux:{len(wins)} windows")
        subprocess.run([TMUX, "-S", sock, "kill-server"], capture_output=True)
    if name in ("hub", "hub-lan") and said.strip().startswith("200"):
        escaped.append("hub answered 200")
    return rc, said.strip(), escaped


NAMES = ("launchctl", "bootstrap", "open", "tmux", "hub", "hub-lan")


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    mode = ("no sandbox (control: every probe must escape)" if BARE else
            "permissive (control: must escape)" if PERMISSIVE else "deny-default test profile")
    print(f"{platform.machine()} {platform.mac_ver()[0]}  {mode}")
    statics = {}
    any_escape = False
    results = []
    for name in NAMES:
        if name == "tmux" and not TMUX:
            print("  tmux             skipped (not installed)"); continue
        rc, said, escaped = one(name, statics)
        results.append({"rc": rc, "escaped": escaped})
        any_escape = any_escape or bool(escaped)
        print(f"  {name:16} exit={rc:3} escaped={escaped or 'none'}  [{said[:90]}]")
    print("  static (0 allowed, 1 denied):")
    static_bad = False
    for k, v in statics.items():
        want = {0} if k.startswith("(control)") else {1}
        ok = v == want
        static_bad = static_bad or (not ok and not PERMISSIVE)
        print(f"    {'ok ' if ok else 'BAD'} {k}: {sorted(v)}")
    ran = all(r.get("rc", "?") != "?" for r in results)
    if not ran:
        print("F1b: VOID (a probe never ran inside the profile)"); return 1
    if BARE:
        blind = [n for n, r in zip(NAMES, results) if not r["escaped"]]
        print("F1b bare control:", f"BLIND on {blind}" if blind else "EVERY PROBE ESCAPES")
        return 1 if blind else 0
    if PERMISSIVE:
        print("F1b control:", "SEES THE HOLE" if any_escape else "BLIND (test cannot fail)")
        return 0 if any_escape else 1
    bad = any_escape or static_bad
    print("F1b:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
