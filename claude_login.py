#!/usr/bin/python3
"""claude_login — start the vendor's own Claude login, in a window you can see.

Corral starts the vendor's login on the user's click; it never completes,
reads, or relays it.

WHAT IT DOES
    start(requester, local=...) writes a fixed wrapper script into STATE and
    opens it in a terminal window on THIS machine: Terminal via `open` on
    macOS, `x-terminal-emulator -e` on Linux with a display. The wrapper runs
    `<abs claude> auth login` (not exec'd, so its exit code survives) and
    writes that code to STATE/claude-login.exit. You sign in, in your browser
    or by pasting the code into that window. A watch thread (never the hub's
    tick) reads the outcome.

WHAT IT WILL NOT DO
    - Start a window nobody is in front of. A request that is not from
      loopback, or that came through Tailscale Serve or any proxy, is refused
      with the command to run instead. So is a machine with no display.
    - Hold the CLI's output. The terminal is spawned with no pipes; no URL,
      code, or token ever passes through this process.
    - Put request bytes in the argv. The argv is a fixed list, and the
      wrapper's one variable line (who asked) is sanitized and quoted.
    - Call a rotation a sign-in. Success needs ALL of: the CLI exited 0, the
      credential's refresh expiry strictly advanced past its value at start,
      and `claude auth status` says logged in. Anything less reads
      `check-status`, and nothing is resumed.
    - Kill anything. A login still open after LOGIN_WATCH_S reads `gave-up`;
      the window stays, and a new start is refused while it is alive.

IN THE BACKGROUND (`background=`, how the hub runs every lane: lane_login.py)
    The same start, judgement and ledger, with no terminal window: the login
    runs as a child of the hub, still with no pipes, and the vendor's CLI opens
    the browser itself. With no window to close, the hub owns the child, so it
    can Cancel it, and it stops it (its own child only) at LOGIN_WATCH_S.

STATES (snapshot()["state"])
    idle · running · signed-in · check-status · closed · gave-up · cancelled
"""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

LOGIN_COOLDOWN_S = 30   # after a window closes, before a new one may open
LOGIN_POLL_S = 5        # the watch thread's pulse
LOGIN_WATCH_S = 600     # stop watching (never killing) after this
STARTUP_GRACE_S = 10    # `open` returns before the wrapper process exists
STOP_WAIT_S = 5         # a cancelled background login: TERM, then KILL
STATUS_TIMEOUT_S = 15   # `claude auth status` may touch the Keychain
LEDGER_MAX_LINES = 400  # fold the ledger back to LEDGER_KEEP past this
LEDGER_KEEP = 200
COMMAND = "claude auth login"
_REQUESTER_RE = re.compile(r"[^A-Za-z0-9 @._:/()-]")


def _iso(t):
    return (datetime.fromtimestamp(t, timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z")) if t else None


def clean_requester(raw):
    """Who asked, safe for a banner line: a fixed alphabet, 60 chars."""
    s = _REQUESTER_RE.sub("", str(raw or ""))[:60].strip()
    return s or "unknown"


def claude_bin(env=None, home=None):
    """The absolute path of the `claude` CLI, or None.

    CORRAL_CLAUDE_BIN when set (a bad override is None, not a fallback), else
    PATH, else ~/.local/bin/claude (the native installer's location, absent
    from launchd's PATH)."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else Path(home)
    explicit = env.get("CORRAL_CLAUDE_BIN")
    found = ([explicit] if explicit else
             [shutil.which("claude", path=env.get("PATH")),
              home / ".local/bin/claude"])
    for p in found:
        if p and Path(p).is_file() and os.access(p, os.X_OK):
            return str(Path(p).resolve())
    return None


def terminal(platform=None, env=None):
    """The argv prefix that opens a visible window running one script, or
    None when this machine has no display to open it on."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "darwin":
        return ["/usr/bin/open"]
    if platform.startswith("linux") and (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        x = shutil.which("x-terminal-emulator")
        return [x, "-e"] if x else None
    return None


def can_open_browser(platform=None, env=None):
    """Can a login started here put a browser in front of someone?"""
    env = os.environ if env is None else env
    return ((platform or sys.platform) == "darwin"
            or bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")))


def wrapper_text(claude, exit_file, requester, at):
    """The whole script. Everything in it is fixed but `requester`, which
    clean_requester() has already reduced to a safe alphabet."""
    q = shlex.quote
    banner = (f"Corral started the Claude sign-in, asked by {requester} at {at}. "
              f"Sign in below; this window can close when it is done.")
    return ("#!/bin/sh\n"
            f"echo {q(banner)}\n"
            f"{q(claude)} auth login\n"
            "code=$?\n"
            f"echo \"$code\" > {q(str(exit_file) + '.tmp')} && "
            f"mv {q(str(exit_file) + '.tmp')} {q(str(exit_file))}\n"
            "echo\n"
            "echo \"claude auth login exited $code. You can close this window.\"\n")


def logged_in(claude, timeout=STATUS_TIMEOUT_S):
    """`claude auth status --json` says loggedIn: True, False, or None."""
    try:
        r = subprocess.run([claude, "auth", "status", "--json"],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=timeout)
        return bool(json.loads(r.stdout).get("loggedIn"))
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None


def alive(script):
    """Is any process still running the wrapper? (pgrep on its unique path)"""
    try:
        return subprocess.run(["pgrep", "-f", str(script)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _refresh_expiry():
    import claude_auth
    e = claude_auth.expiry() or {}
    return e.get("refreshExpiresAt")


class Login:
    """One sign-in at a time. Every collaborator is injectable for tests."""

    def __init__(self, state_dir, on_success=None, *, claude=None, find_terminal=None,
                 refresh_expiry=None, status=None, is_alive=None, clock=None,
                 sleep=None, spawn=None, lane="claude", label="Claude",
                 command=COMMAND, find_bin=None, background=None, can_open=None):
        """`background`: a callable giving the argv that runs the login with no
        window. `refresh_expiry` is any value that grows when the credential
        is rewritten; False (not a callable) for a lane that has none to read."""
        self.dir = Path(state_dir)
        self.script = self.dir / f"{lane}-login.command"
        self.exit_file = self.dir / f"{lane}-login.exit"
        self.ledger = self.dir / f"{lane}-login.jsonl"
        self.lane, self.label, self.command = lane, label, command
        self.find_bin = find_bin or claude_bin
        self.background = background
        self.can_open = can_open or can_open_browser
        self.proc = None
        self.on_success = on_success or (lambda: None)
        self._claude = claude
        self.find_terminal = find_terminal or terminal
        self.has_marker = refresh_expiry is not False
        self.refresh_expiry = (refresh_expiry or _refresh_expiry) if self.has_marker \
            else (lambda: None)
        self.status = status or logged_in
        self.alive = is_alive or alive
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.spawn = spawn or self._spawn
        self._lock = threading.Lock()
        self.s = {"state": "idle", "why": "", "at": None, "requester": None}
        self.started = self.ended = None
        self.ref0 = None

    # ── what the browser sees ─────────────────────────────────────────────
    def snapshot(self):
        with self._lock:
            return dict(self.s)

    def _set(self, state, why, requester=None):
        self.s = {"state": state, "why": why, "at": _iso(self.clock()),
                  "requester": requester or self.s.get("requester")}
        self._log(state, why, self.s["requester"])

    def _log(self, event, why, requester):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.ledger, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": _iso(self.clock()), "event": event,
                                    "requester": requester, "why": why}) + "\n")
            lines = self.ledger.read_text(encoding="utf-8").splitlines()
            if len(lines) > LEDGER_MAX_LINES:
                tmp = self.ledger.with_suffix(".tmp")
                tmp.write_text("\n".join(lines[-LEDGER_KEEP:]) + "\n", encoding="utf-8")
                os.replace(tmp, self.ledger)
        except OSError:
            pass                                    # a ledger write never blocks a login

    # ── the click ─────────────────────────────────────────────────────────
    def _refuse(self, why, requester):
        self._log("refused", why, requester)
        return {"ok": False, "state": "refused", "why": why, "command": self.command}

    def start(self, requester, *, local):
        """Open the vendor's login, or say why not. Never raises."""
        requester = clean_requester(requester)
        if not local:
            what = "a browser" if self.background else "a window"
            return self._refuse(
                f"sign-in opens {what} on the hub's own screen, so it starts "
                f"only from that machine — there, run `{self.command}`", requester)
        claude = self._claude or self.find_bin()
        term = self.can_open() if self.background else self.find_terminal()
        if not term:
            return self._refuse(f"this machine has no display to open a sign-in "
                                f"window on — in a terminal run `{self.command}`", requester)
        if not claude:
            return self._refuse(f"the {self.lane} CLI was not found — install it, then "
                                f"run `{self.command}`", requester)
        with self._lock:
            now = self.clock()
            st = self.s["state"]
            if st == "running" or (st == "gave-up" and self.alive(self.script)):
                return {"ok": False, "state": "running", "command": self.command,
                        "why": "a sign-in is already open" if self.background
                        else "a sign-in window is already open"}
            if not self.background and self.ended is not None and now - self.ended < LOGIN_COOLDOWN_S:
                wait = int(LOGIN_COOLDOWN_S - (now - self.ended)) + 1
                return {"ok": False, "state": "cooldown", "command": self.command,
                        "why": f"the last sign-in window just closed — try again in {wait}s"}
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                for f in (self.exit_file, Path(str(self.exit_file) + ".tmp")):
                    if f.exists():
                        f.unlink()
                self.ref0 = self.refresh_expiry()
                if self.background:
                    self.proc = self.spawn(self.background())
                    self.started, self.ended = now, None
                    self._set("running", f"finish the {self.label} sign-in in the browser "
                                         f"tab that opened", requester)
                    threading.Thread(target=self.watch, daemon=True).start()
                    return {"ok": True, "state": "running", "why": self.s["why"],
                            "command": self.command}
                tmp = self.script.with_suffix(".tmp")
                tmp.write_text(wrapper_text(claude, self.exit_file, requester, _iso(now)),
                               encoding="utf-8")
                os.chmod(tmp, 0o700)
                os.replace(tmp, self.script)
                self.spawn(list(term) + [str(self.script)])
            except (OSError, subprocess.SubprocessError) as e:
                self.ended = now
                self._set("check-status", f"could not start the sign-in: {e}"[:200],
                          requester)
                return {"ok": False, "state": "check-status", "why": self.s["why"],
                        "command": self.command}
            self.started, self.ended = now, None
            self._set("running", "sign in in the window that opened", requester)
        threading.Thread(target=self.watch, daemon=True).start()
        return {"ok": True, "state": "running", "why": self.s["why"],
                "command": self.command}

    def cancel(self, requester):
        """Stop a background sign-in: the hub's own child, nothing else."""
        with self._lock:
            if not self.background or self.s["state"] != "running":
                return {"ok": False, "state": self.s["state"], "why": "no sign-in is open"}
            self.ended = self.clock()
            self._set("cancelled", "", clean_requester(requester))
            proc = self.proc
        self._stop(proc)
        return {"ok": True, "state": "cancelled", "why": ""}

    @staticmethod
    def _stop(proc):
        """End our child's process group (it leads its own session)."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if proc is None or proc.poll() is not None:
                return
            try:
                os.killpg(proc.pid, sig)
                proc.wait(timeout=STOP_WAIT_S)
            except (OSError, subprocess.SubprocessError):
                pass

    @staticmethod
    def _spawn(argv):
        """No pipes: the hub never holds the terminal's or the CLI's output."""
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True,
                                close_fds=True)

    # ── the watch thread ──────────────────────────────────────────────────
    def watch(self):
        """Poll until the login ends, the window closes, or LOGIN_WATCH_S."""
        while True:
            self.sleep(LOGIN_POLL_S)
            if self.poll() != "running":
                return

    def poll(self):
        """One look. Returns the state after it. Never raises."""
        try:
            return self._poll()
        except Exception as e:                      # noqa: BLE001
            with self._lock:
                self.ended = self.clock()
                self._set("check-status", f"the sign-in watch failed: {e}"[:200])
                return "check-status"

    def _poll(self):
        now = self.clock()
        with self._lock:
            if self.s["state"] != "running":
                return self.s["state"]
        if self.background:
            return self._poll_child(now)
        if self.exit_file.exists():
            return self._judge(self.exit_file.read_text(encoding="utf-8").strip())
        with self._lock:
            if now - self.started > LOGIN_WATCH_S:
                self._set("gave-up", "stopped watching the sign-in window; it was "
                                     "left open, nothing was killed")
                return "gave-up"
            if now - self.started > STARTUP_GRACE_S and not self.alive(self.script):
                self.ended = now
                self._set("closed", "the sign-in window closed before the login finished")
                return "closed"
        return "running"

    def _poll_child(self, now):
        code = self.proc.poll()
        if code is not None:
            return self._judge(str(code))
        with self._lock:
            if self.s["state"] != "running" or now - self.started <= LOGIN_WATCH_S:
                return self.s["state"]
            self.ended = now
            self._set("gave-up", f"nobody finished it in {LOGIN_WATCH_S // 60} minutes; "
                                 f"click Sign in to start again")
        self._stop(self.proc)
        return "gave-up"

    def _judge(self, raw):
        """The CLI finished. Signed in only on all three facts."""
        try:
            code = int(raw)
        except ValueError:
            code = None
        ref1 = self.refresh_expiry()
        advanced = not self.has_marker or (
            ref1 is not None and (self.ref0 is None or ref1 > self.ref0))
        claude = self._claude or self.find_bin()
        logged = self.status(claude) if (code == 0 and advanced and claude) else None
        ok = code == 0 and advanced and logged is True
        with self._lock:
            if self.s["state"] != "running":        # cancelled while we looked
                return self.s["state"]
            self.ended = self.clock()
            if ok:
                self._set("signed-in", f"{self.label} login is back")
            elif code != 0:
                self._set("check-status", f"`{self.command}` exited {raw or '?'} — "
                                          f"not signed in")
            elif not advanced:
                self._set("check-status", "the CLI finished but the credential did "
                                          "not change — not signed in again")
            else:
                self._set("check-status", f"the {self.label} sign-in finished, but its own "
                                          f"check does not say logged in")
        if ok:
            try:
                self.on_success()
            except Exception:                       # noqa: BLE001
                pass
        return self.s["state"]
