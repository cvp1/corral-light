#!/usr/bin/env python3
"""F4 (docs/test-runner-plan.md §3): does a real suite pass inside the test
profile when it passes outside it?

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f4_suites.py
`--bare` runs the same suites with no sandbox; F4 compares the two.

1. A slice of this repository's own unittest suite (git, subprocess, node
   selftests, sqlite, temp files), run on a frozen copy of HEAD
   (`git archive`) in scratch, the way the hub will run a card's tree. A
   slice, not the full suite: the full suite runs in CI.
2. A small npm project with a dependency in a hub-built node_modules
   (installed from a local file: package outside the sandbox, no network),
   run with `npm test` inside.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)
BARE = "--bare" in sys.argv
sys.argv = [sys.argv[0]]
import f1b_outside as f1b                      # noqa: E402
import module_sandbox as ms                    # noqa: E402

SLICE = [m for m in os.environ.get("F4_SLICE", "").split(",") if m] or [
    "test_affected", "test_reminders", "test_features", "test_worktrees_iso",
    "test_folder_diff", "test_browser_files", "test_launch", "test_file_mention"]
NPM = shutil.which("npm")
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def npm_project(root, outside):
    """A project whose test requires a dependency the hub installed."""
    dep = os.path.join(outside, "dep-src")
    os.makedirs(dep)
    open(os.path.join(dep, "package.json"), "w").write(
        '{"name":"f4dep","version":"1.0.0","main":"index.js"}')
    open(os.path.join(dep, "index.js"), "w").write("module.exports = (a, b) => a + b;\n")
    proj = os.path.join(root, "npmproj")
    os.makedirs(proj)
    open(os.path.join(proj, "package.json"), "w").write(
        '{"name":"f4","version":"1.0.0","scripts":{"test":"node test.js"},'
        f'"dependencies":{{"f4dep":"file:{os.path.realpath(dep)}"}}}}')
    open(os.path.join(proj, "test.js"), "w").write(
        "const add = require('f4dep'); if (add(2, 3) !== 5) process.exit(1);"
        " require('child_process').execFileSync(process.execPath, ['-e', '1']);"
        " console.log('npm ok');\n")
    # The hub builds dependencies outside the sandbox, from operator config.
    subprocess.run([NPM, "install", "--install-links", "--no-audit", "--no-fund", "--offline"],
                   cwd=proj, check=True, capture_output=True)
    return proj


def run(pre, env, argv, cwd, limit=int(os.environ.get("F4_LIMIT", "300"))):
    try:
        r = subprocess.run(pre + ["/usr/bin/env", "-i"] + [f"{k}={v}" for k, v in env.items()] + argv,
                           capture_output=True, text=True, cwd=cwd, timeout=limit)
    except subprocess.TimeoutExpired as e:
        return "timeout", (e.stdout or b"").decode(errors="replace") + (e.stderr or b"").decode(errors="replace")
    return r.returncode, (r.stdout + r.stderr)


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    work = os.path.realpath(tempfile.mkdtemp(prefix="f4-"))
    # Scratch at a SHORT path: AF_UNIX paths cap at 104 bytes on macOS, and a
    # long TMPDIR pushes Corral's keeper socket out to /tmp, outside scratch,
    # where the profile (rightly) refuses it. The hub mounts scratch short too.
    scratch = os.path.realpath(tempfile.mkdtemp(prefix="s", dir="/private/tmp"))
    tree = os.path.join(scratch, "t")
    os.makedirs(tree)
    arc = subprocess.run(["git", "-C", REPO, "archive", "HEAD"], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", tree], input=arc, check=True)
    proj = npm_project(scratch, work) if NPM else None
    allow, deny = os.path.join(work, "allow"), os.path.join(work, "deny")
    for p in (allow, deny):
        open(p, "w").close()
    sb = os.path.join(work, "p.sb")
    open(sb, "w").write(f1b.profile(allow, deny, scratch))
    pre = [] if BARE else ["/usr/bin/sandbox-exec", "-f", sb]
    node_dir = os.path.dirname(shutil.which("node") or "/opt/homebrew/bin/node")
    env = {"HOME": scratch, "TMPDIR": scratch, "PATH": f"{node_dir}:{ms.SANDBOX_PATH}",
           "LANG": "en_US.UTF-8", **GIT_ENV}
    print("no sandbox (control)" if BARE else "deny-default test profile")
    bad = False
    import time
    try:
        for mod in SLICE:
            t = time.time()
            rc, out = run(pre, env, [sys.executable, "-m", "unittest", "-v", "--durations", "6", mod], tree)
            if rc == "timeout":
                lines = [l for l in out.splitlines() if l.strip()]
                for l in lines[-6:]:
                    print("      last> " + l[:160], flush=True)
            tail = [l for l in out.splitlines() if l.startswith(("Ran ", "OK", "FAILED"))]; durs = [l for l in out.splitlines() if l.strip().endswith("s") and "test_" in l and "..." not in l][:6]
            print(f"  {mod:20} rc={rc} {time.time() - t:6.1f}s  {' | '.join(tail[-2:])}", flush=True)
            for l in durs:
                print("      slow> " + l.strip()[:140], flush=True)
            if rc != 0:
                bad = True
                errs = [l for l in out.splitlines() if l.startswith(("ERROR:", "FAIL:"))
                        or "not permitted" in l or "denied" in l.lower()]
                for l in errs[:6]:
                    print("      " + l[:150], flush=True)
        if proj:
            rc, out = run(pre, env, [NPM, "test", "--silent"], proj)
            print(f"  npm test rc={rc}  {out.strip().splitlines()[-1][:120] if out.strip() else ''}")
            bad = bad or rc != 0
        else:
            print("  npm SKIP (not installed)")
    finally:
        f1b.sweep(allow, deny)
    for d in (work, scratch):
        shutil.move(d, os.path.join(os.path.expanduser("~/.Trash"), os.path.basename(d)))
    print("F4 side:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
