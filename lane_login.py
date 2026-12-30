#!/usr/bin/env python3
"""lane_login — sign in to any assistant from the wall, in your own browser.

One claude_login.Login per lane, in background mode: a click starts the
vendor's own login as a child of the hub, the vendor's CLI opens the browser,
and the wall shows it running, done or failed. No terminal window.

    Claude   claude auth login
    ChatGPT  codex login               (the adapter's own codex and CODEX_HOME)
    Grok     grok login --oauth
    Gemini   the ACP server's `authenticate` (Google has no login command)

Measured 2026-12-29 on macOS: each opens the browser and takes its own
callback with stdin and stdout on /dev/null. So the hub never holds a URL,
code or token here either.

A new lane that signs in to a vendor is one more row in LANES.

`python3 lane_login.py run <lane>` is that child. It exits with the vendor's
code, and stops the vendor by itself at the time limit, so a hub restart
cannot leave a login listening for ever.
"""
import os
import signal
import subprocess
import sys
from pathlib import Path

import claude_login

HERE = Path(__file__).resolve().parent
EXIT_TIMEOUT = 124
# An API key in the environment must not stand in for the sign-in.
STRIP_ENV = ("ANTHROPIC_", "OPENAI_", "GEMINI_", "GOOGLE_", "XAI_", "GROK_")


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith(STRIP_ENV)}
    env.pop("NO_BROWSER", None)
    return env


def _mtime(path):
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return None


# ── ChatGPT ───────────────────────────────────────────────────────────────

def _codex_bin():
    import codex_launcher as c
    return str(c.BUNDLED_CODEX) if c.BUNDLED_CODEX.is_file() else None


def _codex_env():
    import codex_launcher as c
    env = c.build_env()                 # CODEX_HOME and node's PATH
    env.pop("NO_BROWSER", None)         # set for panes; here a browser is the point
    return env


def _codex_run():
    import codex_launcher as c
    c.CODEX_HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    return _exec([_codex_bin(), "login"], _codex_env())


def _codex_ok(codex):
    try:
        return subprocess.run([codex, "login", "status"], env=_codex_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,
                              timeout=claude_login.STATUS_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def _codex_saved():
    import codex_launcher as c
    return c.auth_present()


# ── Grok ──────────────────────────────────────────────────────────────────

def _grok_bin():
    import grok_launcher as g
    return g.resolve_grok()


def _grok_run():
    """`grok login` drops the saved login as it starts (seen 2026-12-29), so a
    cancelled sign-in would leave you signed out. Keep the old file beside it,
    unread, and put it back unless a new login was saved."""
    import grok_launcher as g
    auth = g.GROK_HOME / "auth.json"
    keep = auth.with_name("auth.json.corral-keep")
    if _grok_saved():
        fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(auth.read_bytes())
    try:
        return _exec([_grok_bin(), "login", "--oauth"], _env())
    finally:
        if keep.exists():
            if _grok_saved():
                keep.unlink()
            else:
                os.replace(keep, auth)


def _grok_saved():
    import grok_launcher as g
    return g.auth_present()


# ── Gemini ────────────────────────────────────────────────────────────────

def _gemini_bin():
    import antigravity_acp_launcher as a
    return None if a.unavailable_reason() else str(a.BINARY)


def _gemini_run():
    """Ask the ACP server to sign in with the method its settings name."""
    import acp
    import antigravity_acp_launcher as a
    import install_antigravity_acp as inst
    inst.select_auth()                  # only where nothing is selected
    os.umask(a.PRIVATE_UMASK)
    client = acp.AcpClient(a.server_argv(), str(Path.home()), env=_env(),
                           strip_env=STRIP_ENV)
    try:
        client.initialize()
        client.request("authenticate", {"methodId": inst.auth_type()},
                       timeout=claude_login.LOGIN_WATCH_S)
        return 0
    except acp.AgentError:
        return 1
    finally:
        client.close()


# ── the table ─────────────────────────────────────────────────────────────

def _claude_saved():
    import claude_auth
    return claude_auth.status().get("ok")


# lane -> label, the command to run by hand, the binary, the child's body, a
# value that moves when the credential is rewritten (False: none to read), the
# vendor's own "am I signed in", and `saved`: is a sign-in on disk now
# (True, False, or None for cannot tell).
LANES = {
    "claude": {
        "label": "Claude", "command": claude_login.COMMAND,
        "bin": claude_login.claude_bin,
        "run": lambda: _exec([claude_login.claude_bin(), "auth", "login"], _env()),
        "marker": None, "check": None, "saved": _claude_saved},
    "codex": {
        "label": "ChatGPT",
        "command": lambda: __import__("codex_launcher").login_command(),
        "bin": _codex_bin, "run": _codex_run,
        "marker": lambda: _mtime(__import__("codex_launcher").CODEX_HOME / "auth.json"),
        "check": _codex_ok, "saved": _codex_saved},
    "grok": {
        "label": "Grok",
        "command": lambda: __import__("grok_launcher").login_command(_grok_bin()),
        "bin": _grok_bin, "run": _grok_run,
        "marker": lambda: _mtime(__import__("grok_launcher").GROK_HOME / "auth.json"),
        "check": lambda _bin: _grok_saved(), "saved": _grok_saved},
    "gemini": {
        "label": "Gemini",
        "command": f"python3 {HERE / 'lane_login.py'} run gemini",
        "bin": _gemini_bin, "run": _gemini_run,
        # Its credential is in the Keychain. The server answers `authenticate`
        # only once it holds a working one, so exit 0 is already the proof.
        "marker": False, "check": lambda _bin: True, "saved": lambda: None},
}


def logins(state_dir, on_success):
    """{lane: Login}. `on_success(lane)` runs once per confirmed sign-in."""
    out = {}
    for lane, row in LANES.items():
        cmd = row["command"]
        out[lane] = claude_login.Login(
            state_dir, on_success=lambda lane=lane: on_success(lane),
            lane=lane, label=row["label"], command=cmd() if callable(cmd) else cmd,
            find_bin=row["bin"], refresh_expiry=row["marker"], status=row["check"],
            background=lambda lane=lane: [sys.executable, str(HERE / "lane_login.py"),
                                          "run", lane])
    return out


def view(logins_by_lane, full=True):
    """What the wall shows per lane. `saved` only in the full document."""
    out = {}
    for lane, login in logins_by_lane.items():
        row = dict(login.snapshot(), label=login.label, command=login.command)
        if full:
            try:
                row["saved"] = LANES[lane]["saved"]()
                row["installed"] = LANES[lane]["bin"]() is not None
            except Exception:                       # noqa: BLE001 — cannot tell
                row["saved"], row["installed"] = None, True
        out[lane] = row
    return out


# ── the child ─────────────────────────────────────────────────────────────

def _exec(argv, env):
    """Run the vendor's CLI in this process group; its code, or 124 at the limit."""
    p = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL)
    try:
        return p.wait(timeout=claude_login.LOGIN_WATCH_S)
    except subprocess.TimeoutExpired:
        return EXIT_TIMEOUT
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "run" or argv[1] not in LANES:
        print(f"usage: lane_login.py run {{{'|'.join(LANES)}}}", file=sys.stderr,
              flush=True)
        return 2
    row = LANES[argv[1]]
    if not row["bin"]():
        print(f"{row['label']} is not installed here", file=sys.stderr, flush=True)
        return 127

    # Cancel arrives as SIGTERM: unwind, so the vendor's process ends with us.
    def stop(_sig, _frame):
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, stop)
    return row["run"]()


if __name__ == "__main__":
    sys.exit(main())
