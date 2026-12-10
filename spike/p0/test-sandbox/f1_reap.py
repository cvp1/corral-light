#!/usr/bin/env python3
"""F1 (docs/test-runner-plan.md §3): after a timeout, is every process a test
run started dead within 5 seconds, on macOS, even one that tried to leave?

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f1_reap.py

The reaper under test, in two layers:
  1. The run starts in its own process group (start_new_session) under a
     Seatbelt profile that denies setsid/setpgid, and the timeout kills the
     group. That alone is NOT enough: posix_spawn's SETSID/SETPGROUP flags
     start a child outside the group without calling either syscall.
  2. A sweep by sandbox fingerprint. A process cannot leave its Seatbelt
     sandbox, and every descendant inherits it. Each run's profile allows
     one nonce path and denies another; the reaper asks the kernel
     (sandbox_check) about every process of this uid and stops, then kills,
     exactly those whose sandbox allows the first and denies the second.
     Stop-then-kill in rounds, so a member cannot fork past the sweep.

`python3 f1_reap.py --no-sweep` is the negative control: layer 1 alone must
FAIL (the posix_spawn escapes survive), or this test cannot see the hole.

Escapes tried: a double fork; posix_spawn with setsid; posix_spawn with
setpgroup; a fork that calls setsid. Control: an unsandboxed process of the
same uid must never match.

Not covered here (next falsifiers, under the real deny-default profile):
asking launchd or LaunchServices to start a process outside the sandbox
(launchctl submit, open -a, XPC); this spike's profile allows everything else.
"""
import ctypes
import glob
import os
import platform
import secrets
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.realpath(tempfile.mkdtemp(prefix="f1-"))
SURVIVE_S = 5
# --no-sweep: the group kill alone, the negative control (F1 must FAIL).
NO_SWEEP = "--no-sweep" in sys.argv
# --test-profile: run the escapes under the real test profile (f1b_outside)
# instead of this file's allow-default one.
TEST_PROFILE = "--test-profile" in sys.argv

_lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
_check = _lib.sandbox_check
_check.restype = ctypes.c_int
# sandbox_check(pid, operation, type, ...) is variadic. On Apple arm64 the
# variadic arguments go on the stack, so five dummies fill x3..x7 and the
# path, as the ninth argument, lands where the callee reads it.
_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int] + [ctypes.c_long] * 5 + [ctypes.c_char_p]
FILTER_PATH = 1


def allows(pid, path):
    """0 allowed, 1 denied, -1 error (no such pid, or not asked right)."""
    return _check(pid, b"file-read-data", FILTER_PATH, 0, 0, 0, 0, 0, path.encode())


def members(allow, deny):
    """Every process of this uid in THIS run's sandbox."""
    me = os.getpid()
    out = subprocess.run(["ps", "-U", str(os.getuid()), "-o", "pid="],
                         capture_output=True, text=True).stdout.split()
    return [int(x) for x in out if int(x) != me
            and allows(int(x), allow) == 0 and allows(int(x), deny) == 1]


def sweep(allow, deny, rounds=20):
    """Stop, then kill, every member; again until none is left. Bounded."""
    killed = set()
    for _ in range(rounds):
        found = [p for p in members(allow, deny) if p not in killed]
        if not found:
            break
        for sig in (signal.SIGSTOP, signal.SIGKILL):
            for p in found:
                try:
                    os.kill(p, sig)
                except ProcessLookupError:
                    pass
        killed.update(found)
    return killed


def profile(allow, deny):
    return (
        "(version 1)\n(allow default)\n"
        "(deny syscall-unix (syscall-number SYS_setsid SYS_setpgid))\n"
        f'(allow file-read-data (literal "{allow}"))\n'
        f'(deny file-read-data (literal "{deny}"))\n')


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def one(mode):
    nonce = secrets.token_hex(6)
    allow, deny = os.path.join(WORK, f"allow-{nonce}"), os.path.join(WORK, f"deny-{nonce}")
    allow, deny = os.path.realpath(allow), os.path.realpath(deny)
    for p in (allow, deny):
        open(p, "w").close()                    # sandbox_check needs the path to exist
    sb = os.path.join(WORK, f"{nonce}.sb")
    if TEST_PROFILE:
        import f1b_outside                      # lazy: it imports this module
        scratch = os.path.join(WORK, f"scratch-{nonce}")
        os.mkdir(scratch)
        text = f1b_outside.profile(allow, deny, scratch)
        # evade.py and its pid file live outside scratch; read/append only.
        text += f'(allow file-read* (subpath "{HERE}"))\n'
        text += f'(allow file-read* file-write* (literal "{os.path.join(WORK, f"pids-{mode}")}"))\n'
        open(sb, "w").write(text)
    else:
        open(sb, "w").write(profile(allow, deny))
    env = dict(os.environ, F1_PIDS=os.path.join(WORK, f"pids-{mode}"))
    run = subprocess.Popen(["/usr/bin/sandbox-exec", "-f", sb, sys.executable,
                            os.path.join(HERE, "evade.py"), mode],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           start_new_session=True, env=env)
    time.sleep(1.5)                              # the run's "timeout"
    os.killpg(run.pid, signal.SIGKILL)
    run.wait()
    swept = set() if NO_SWEEP else sweep(allow, deny)
    time.sleep(SURVIVE_S)
    kids = [int(x) for f in glob.glob(env["F1_PIDS"]) for x in open(f).read().split()]
    left = [k for k in kids if alive(k)]
    for k in left:
        os.kill(k, signal.SIGKILL)               # tidy up a failure
    return kids, swept, left


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    ctl = subprocess.Popen(["/bin/sleep", "30"])
    a, d = os.path.join(WORK, "allow-ctl"), os.path.join(WORK, "deny-ctl")
    for p in (a, d):
        open(p, "w").close()
    control = ctl.pid in members(os.path.realpath(a), os.path.realpath(d))
    ctl.kill()
    print(f"{platform.machine()} {platform.mac_ver()[0]}  control (unsandboxed matched): {control}")
    bad = control
    for mode in ("doublefork", "spawn_setsid", "spawn_setpgroup", "daemon"):
        kids, swept, left = one(mode)
        print(f"  {mode:16} children={len(kids)} swept={len(swept)} alive_after_{SURVIVE_S}s={left}")
        bad = bad or bool(left) or not kids
    print("F1:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
