#!/usr/bin/env python3
"""repair — put back an assistant's adapter when it is missing, on a click.

Runs `npm install` in spike/, which installs exactly what package-lock.json
pins (a missing package is added; the others are left alone), then re-applies
the pinned Claude patch. Fixed argv, no shell, nothing from the request but a
lane name checked against LANES. One at a time, stopped at LIMIT_S.

A Homebrew install is refused: its files belong to brew.
"""
import os
import shutil
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIMIT_S = 600
LANES = {"codex": "codex-acp", "codex-local": "codex-acp",
         "claude": "claude-agent-acp"}


def missing(lane, root=ROOT):
    return not (Path(root) / "spike/node_modules/.bin" / LANES[lane]).exists()


def _patch(root):
    import adapter_patches
    adapter_patches.apply(Path(root) / "spike")


class Repair:
    """Every collaborator is injectable for tests."""

    def __init__(self, on_done=None, root=ROOT, run=subprocess.run, npm=None, patch=_patch):
        self.on_done = on_done or (lambda lane: None)
        self.root, self.run, self.patch = Path(root), run, patch
        self.npm = npm or (lambda: shutil.which("npm") or
                           next((p for p in ("/opt/homebrew/bin/npm", "/usr/local/bin/npm")
                                 if os.access(p, os.X_OK)), None))
        self._lock = threading.Lock()
        self.s = {"state": "idle", "lane": None, "why": ""}

    def snapshot(self):
        with self._lock:
            return dict(self.s)

    def _set(self, **kw):
        with self._lock:
            self.s = {**self.s, **kw}

    def start(self, lane):
        import install_kind
        if lane not in LANES:
            return {"ok": False, "why": "there is nothing to install for this assistant"}
        if install_kind.is_homebrew(self.root):
            return {"ok": False, "why": "this copy came from Homebrew; reinstall it with Homebrew"}
        npm = self.npm()
        if not npm:
            return {"ok": False, "why": "Node.js is not installed on the hub's machine; "
                                        "install it from nodejs.org, then try again"}
        with self._lock:
            if self.s["state"] == "running":
                return {"ok": False, "why": "already installing"}
            self.s = {"state": "running", "lane": lane, "why": "installing the missing part…"}
        threading.Thread(target=self._go, args=(lane, npm), daemon=True, name="repair").start()
        return {"ok": True, "why": self.s["why"]}

    def _go(self, lane, npm):
        try:
            r = self.run([npm, "install", "--no-audit", "--no-fund"], cwd=str(self.root / "spike"),
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=LIMIT_S,
                         env={**os.environ, "PATH": f"{Path(npm).parent}:{os.environ.get('PATH', '')}"})
            if r.returncode == 0:
                self.patch(self.root)
            if r.returncode != 0 or missing(lane, self.root):
                last = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["no reason given"]
                return self._set(state="failed", why=f"the install did not work: {last[0][:160]}")
        except Exception as e:                      # noqa: BLE001 — reported, never raised
            return self._set(state="failed", why=f"the install did not work: {str(e)[:160]}")
        self._set(state="done", why="installed")
        try:
            self.on_done(lane)
        except Exception:                           # noqa: BLE001
            pass
