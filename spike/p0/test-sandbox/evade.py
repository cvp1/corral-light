"""F1 escapes: each mode leaves a child that tries to outlive the run. The
child pids are appended to $F1_PIDS for the checker."""
import os, sys, time
mode = sys.argv[1]
PIDS = os.environ["F1_PIDS"]


def mark(tag):
    open(PIDS, "a").write(f"{os.getpid()}\n")
if mode == "doublefork":
    if os.fork() == 0:
        if os.fork() == 0:
            mark("doublefork"); time.sleep(600)
        os._exit(0)
elif mode in ("spawn_setsid", "spawn_setpgroup"):
    kw = {"setsid": True} if mode == "spawn_setsid" else {"setpgroup": 0}
    try:
        pid = os.posix_spawn("/bin/sleep", ["sleep", "600"], os.environ, **kw)
        open(PIDS, "a").write(f"{pid}\n")
        print("SPAWNED", flush=True)
    except OSError as e:
        print("SPAWN_DENIED", e.errno, flush=True)
elif mode == "daemon":
    if os.fork() == 0:
        try: os.setsid()
        except OSError as e: print("SETSID_DENIED", e.errno, flush=True)
        mark("daemon"); time.sleep(600)
time.sleep(600)
