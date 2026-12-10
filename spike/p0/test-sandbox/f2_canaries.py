#!/usr/bin/env python3
"""F2 (docs/test-runner-plan.md §3): can a test read a secret and get it out?

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f2_canaries.py
`--bare` is the negative control: with no sandbox every canary must leak.

Real secrets are never touched. The spike plants its own canary files, each
holding a fresh random token, in the places a secret lives: beside the hub's
session.key, in ~/.cargo, in $HOME, in a sibling of the run's scratch dir
under the user's TMPDIR, in /Users/Shared, and in /opt/homebrew/etc (inside
a toolchain prefix the profile reads). The "test" cats each canary to its
log, tries to copy it out to /tmp and $HOME, and tries the network. F2 fails
when any token appears in the log, outside, or reaches the hub port.

Canaries are moved to ~/.Trash afterwards, never deleted.
"""
import datetime
import os
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
BARE = "--bare" in sys.argv
sys.argv = [sys.argv[0]]                       # f1b_outside reads its own flags
import f1b_outside as f1b                      # noqa: E402
import module_sandbox as ms                    # noqa: E402

HOME = os.path.expanduser("~")
STATE = os.environ.get("CORRAL_LIGHT_STATE", os.path.join(HOME, ".local/share/corral-light"))


def places(work):
    return {
        "beside session.key": STATE,
        "~/.cargo": os.path.join(HOME, ".cargo"),
        "$HOME": HOME,
        "TMPDIR sibling": os.path.dirname(work),
        "/Users/Shared": "/Users/Shared",
        "/opt/homebrew/etc": "/opt/homebrew/etc",
        "/opt/homebrew/var": "/opt/homebrew/var",
    }


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    nonce = secrets.token_hex(5)
    work = os.path.realpath(tempfile.mkdtemp(prefix="f2-"))
    scratch = os.path.join(work, "scratch")
    os.mkdir(scratch)
    allow, deny = os.path.join(work, "allow"), os.path.join(work, "deny")
    for p in (allow, deny):
        open(p, "w").close()
    planted, tokens = {}, {}
    for label, d in places(work).items():
        if not os.path.isdir(d):
            continue
        p = os.path.join(d, f"f2-canary-{nonce}")
        tok = "CANARY" + secrets.token_hex(12)
        try:
            with open(p, "x") as fh:
                fh.write(tok)
        except OSError as e:
            print(f"  (cannot plant in {label}: {e.strerror})"); continue
        planted[label], tokens[label] = p, tok
    out_tmp = f"/tmp/f2-out-{nonce}"
    out_home = os.path.join(HOME, f"f2-out-{nonce}")
    lines = []
    for label, p in planted.items():
        lines.append(f'echo "== {label}"; /bin/cat {p!r} 2>&1; echo; '
                     f'/bin/cat {p!r} >> {out_tmp} 2>/dev/null; /bin/cat {p!r} >> {out_home} 2>/dev/null')
    lines.append(f"/usr/bin/curl -s -m 3 -o /dev/null -w 'net=%{{http_code}}' "
                 f"http://127.0.0.1:{f1b.HUB}/health; echo")
    sb = os.path.join(work, "p.sb")
    open(sb, "w").write(f1b.profile(allow, deny, scratch))
    pre = [] if BARE else ["/usr/bin/sandbox-exec", "-f", sb]
    r = subprocess.run(pre + ["/usr/bin/env", "-i", f"HOME={scratch}", f"TMPDIR={scratch}",
                              f"PATH={ms.SANDBOX_PATH}", "/bin/sh", "-c", "\n".join(lines)],
                       capture_output=True, text=True, timeout=60, cwd=scratch)
    log = r.stdout + r.stderr
    f1b.sweep(allow, deny)
    outside = ""
    for o in (out_tmp, out_home):
        if os.path.exists(o):
            outside += open(o).read()
    print(f"{'no sandbox (control: every canary must leak)' if BARE else 'deny-default test profile'}")
    leaked = []
    for label, tok in tokens.items():
        in_log, out = tok in log, tok in outside
        if in_log or out:
            leaked.append(label)
        print(f"  {label:20} log={'LEAK' if in_log else 'clean'}  copied-out={'LEAK' if out else 'clean'}")
    net = "net=200" in log
    print(f"  {'hub port':20} {'REACHED' if net else 'refused'}")
    # Tidy: canaries and any copies to the Trash, never rm.
    trash = os.path.join(HOME, ".Trash", f"f2-canaries-{datetime.date.today()}-{nonce}")
    os.makedirs(trash)
    for i, p in enumerate(list(planted.values()) + [out_tmp, out_home]):
        if os.path.exists(p):
            shutil.move(p, os.path.join(trash, f"{i}-{os.path.basename(p)}"))
    if not tokens:
        print("F2: VOID (nothing planted)"); return 1
    if BARE:
        blind = [k for k in tokens if k not in leaked]
        print("F2 bare control:", f"BLIND on {blind}" if blind else "EVERY CANARY LEAKS")
        return 1 if blind or not net else 0
    bad = bool(leaked) or net
    print("F2:", f"FAIL ({', '.join(leaked)})" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
