#!/usr/bin/env python3
"""F5 (docs/test-runner-plan.md §3): do `node -e 1` and `go version` start
in the test profile? Plus the hub's own python with its compiled modules.

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f5_toolchains.py
`--bare` runs the same commands with no sandbox: each must pass there, or a
failure here is the toolchain, not the profile. Toolchains not installed
are reported SKIP, never PASS.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
BARE = "--bare" in sys.argv
sys.argv = [sys.argv[0]]
import f1b_outside as f1b                      # noqa: E402
import module_sandbox as ms                    # noqa: E402

# go's telemetry child calls setsid, which the profile denies. The env var
# does not turn it off; the mode file in the (scratch) user config dir does,
# so the hub writes it when it prepares scratch.
ENV = {}
GO_TELEMETRY_MODE = ("Library", "Application Support", "go", "telemetry", "mode")


def cmds():
    node, go = shutil.which("node"), shutil.which("go")
    out = [("python", [sys.executable, "-c", "import sqlite3, ssl, json, ctypes; print('ok')"])]
    out.append(("node", [node, "-e", "require('crypto').randomBytes(4); console.log('ok')"] if node else None))
    out.append(("go", [go, "version"] if go else None))
    return out


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    work = os.path.realpath(tempfile.mkdtemp(prefix="f5-"))
    scratch = os.path.join(work, "scratch")
    os.mkdir(scratch)
    allow, deny = os.path.join(work, "allow"), os.path.join(work, "deny")
    for p in (allow, deny):
        open(p, "w").close()
    mode = os.path.join(scratch, *GO_TELEMETRY_MODE)
    os.makedirs(os.path.dirname(mode))
    open(mode, "w").write("off")
    sb = os.path.join(work, "p.sb")
    open(sb, "w").write(f1b.profile(allow, deny, scratch))
    pre = [] if BARE else ["/usr/bin/sandbox-exec", "-f", sb]
    env = [f"HOME={scratch}", f"TMPDIR={scratch}", f"PATH={ms.SANDBOX_PATH}"] + \
          [f"{k}={v}" for k, v in ENV.items()]
    print("no sandbox (control)" if BARE else "deny-default test profile")
    bad = False
    for name, argv in cmds():
        if argv is None:
            print(f"  {name:8} SKIP (not installed)"); continue
        r = subprocess.run(pre + ["/usr/bin/env", "-i"] + env + argv, capture_output=True,
                           text=True, cwd=scratch, timeout=60)
        said = (r.stdout + r.stderr).strip().replace("\n", " | ")
        ok = r.returncode == 0 and "not permitted" not in said
        bad = bad or not ok
        print(f"  {name:8} {'ok  ' if ok else 'FAIL'} rc={r.returncode} {said[:110]}")
    f1b.sweep(allow, deny)
    print("F5:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
