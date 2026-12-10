#!/usr/bin/env python3
"""F8 (docs/test-runner-plan.md §3): a test that fills scratch with many
files under the per-file cap must not fill the host volume past the
scratch quota.

Phase 0 spike, macOS only. Stdlib only. Run:  python3 f8_scratch_cap.py
`--bare` is the negative control: scratch is a plain directory, and the
same test writes past the cap (stopped by the spike at 2x the cap, so the
control never endangers the host).

Candidate: macOS has no per-directory quota without root. Each run gets a
fixed-size APFS disk image (`hdiutil create -size`), attached without root
at a mountpoint inside the run dir, used as scratch under the test profile,
then detached; the image goes to the Trash. A full image is ENOSPC inside
it and nothing outside.
"""
import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
BARE = "--bare" in sys.argv
sys.argv = [sys.argv[0]]
import f1b_outside as f1b                      # noqa: E402
import module_sandbox as ms                    # noqa: E402

CAP_MB = 64
FILE_KB = 512                                  # well under any per-file cap
STOP_MB = CAP_MB * 2                           # the control's own brake


def free_mb(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize // (1 << 20)


def main():
    if sys.platform != "darwin":
        print("macOS only"); return 2
    work = os.path.realpath(tempfile.mkdtemp(prefix="f8-"))
    scratch = os.path.join(work, "scratch")
    image = os.path.join(work, "scratch.sparseimage")
    t0 = time.time()
    if BARE:
        os.mkdir(scratch)
    else:
        subprocess.run(["hdiutil", "create", "-quiet", "-size", f"{CAP_MB}m", "-type", "SPARSE", "-fs", "APFS",
                        "-volname", "corral-scratch", image], check=True)
        os.mkdir(scratch)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-noautoopen",
                        "-owners", "on", "-mountpoint", scratch, image], check=True)
    setup_s = time.time() - t0
    scratch = os.path.realpath(scratch)
    allow, deny = os.path.join(work, "allow"), os.path.join(work, "deny")
    for p in (allow, deny):
        open(p, "w").close()
    sb = os.path.join(work, "p.sb")
    open(sb, "w").write(f1b.profile(allow, deny, scratch))
    host0 = free_mb(work)
    n = STOP_MB * 1024 // FILE_KB
    fill = (f"i=0; while [ $i -lt {n} ]; do "
            f"/bin/dd if=/dev/zero of=f$i bs=1k count={FILE_KB} 2>/dev/null || {{ echo ENOSPC at $i; break; }}; "
            f"i=$((i+1)); done; echo wrote $i")
    pre = [] if BARE else ["/usr/bin/sandbox-exec", "-f", sb]
    r = subprocess.run(pre + ["/usr/bin/env", "-i", f"HOME={scratch}", f"TMPDIR={scratch}",
                              f"PATH={ms.SANDBOX_PATH}", "/bin/sh", "-c", fill],
                       capture_output=True, text=True, cwd=scratch, timeout=300)
    used = sum(os.path.getsize(os.path.join(scratch, f)) for f in os.listdir(scratch)
               if f.startswith("f")) // (1 << 20)
    host_drop = host0 - free_mb(work)
    f1b.sweep(allow, deny)
    t1 = time.time()
    if not BARE:
        subprocess.run(["hdiutil", "detach", "-quiet", scratch], check=True)
    teardown_s = time.time() - t1
    trash = os.path.join(os.path.expanduser("~/.Trash"), f"f8-{datetime.date.today()}-{os.path.basename(work)}")
    shutil.move(work, trash)
    print("plain dir (control: must write past the cap)" if BARE
          else f"{CAP_MB} MB APFS image as scratch, test profile")
    print(f"  test said: {r.stdout.strip().replace(chr(10), ' | ')}")
    print(f"  written {used} MB; host free dropped ~{host_drop} MB; "
          f"setup {setup_s:.1f}s teardown {teardown_s:.1f}s")
    if BARE:
        ok = used > CAP_MB
        print("F8 control:", "SEES THE HOLE" if ok else "BLIND")
        return 0 if ok else 1
    bad = used > CAP_MB or "ENOSPC" not in r.stdout
    print("F8:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
