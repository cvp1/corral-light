#!/usr/bin/env python3
"""What the wall offers when a conversation stops: the reason it keeps, the
carry-on it can arm, and the missing part it can put back.

    python3 test_stop_actions.py
"""
import os
import shutil
import subprocess
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state("light-stops-")
import repair                                                     # noqa: E402
import sessions                                                   # noqa: E402

HERE = Path(__file__).resolve().parent
LIMIT = ("session/prompt: {'message': \"You've hit your session limit · "
         "resets 1pm (America/Phoenix)\"}")


def wait_for(cond, t=10):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class TheStop(unittest.TestCase):
    """A real pane over the fake agent, stopped for real."""

    def setUp(self):
        self.dir = tmpdir(self, "stops-agent-")
        fake = {"label": "Fake", "argv": [shutil.which("python3"),
                str(HERE / "testkit/fake_acp_agent.py")], "posture_via_config_dir": False,
                "tools": True, "env": {"FAKE_ACP_DIR": str(self.dir)}}
        p = mock.patch.dict(sessions.AGENTS, {"fake": fake})
        p.start()
        self.addCleanup(p.stop)
        self.mgr = sessions.Manager()
        self.pane = self.mgr.create("fake", str(self.dir))
        self.addCleanup(self.mgr.close, self.pane.id)
        self.assertEqual(self.pane.state, "ready", self.pane.error)

    def test_it_says_why_and_forgets_on_resume(self):
        self.pane._dead(LIMIT)
        s = self.pane.snapshot()
        self.assertEqual(s["stop"]["cause"], "usage-limit")
        self.assertIn("resume-at", s["stop"]["actions"])
        self.assertIn("session limit", s["error"])          # the vendor's words stay
        self.pane._dead(None)                               # the reap after it
        self.assertEqual(self.pane.snapshot()["stop"]["cause"], "usage-limit")
        self.pane.resume()
        self.assertEqual(self.pane.state, "ready", self.pane.error)
        self.assertIsNone(self.pane.snapshot()["stop"])

    def test_carry_on_is_armed_shown_and_sends_once_at_its_time(self):
        self.pane._dead(LIMIT)
        at = datetime.now(timezone.utc) + timedelta(minutes=30)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.mgr.schedule.add(None, None, "echo-me carry on", stamp, action="resume",
                              pane_id=self.pane.id)
        self.assertEqual(self.pane.snapshot()["resumeAt"], stamp)
        self.mgr.schedule.tick(at - timedelta(minutes=1))
        self.assertEqual(self.pane.state, "dead")           # not a minute early
        self.mgr.schedule.tick(at + timedelta(seconds=5))
        self.assertTrue(wait_for(lambda: any("echo-me carry on" in str(e["data"])
                                             for e in self.pane.events if e["kind"] == "user")))
        self.assertEqual(self.mgr.schedule.list(), [])
        self.assertIsNone(self.pane.snapshot()["resumeAt"])


class TheRepair(unittest.TestCase):
    def setUp(self):
        self.root = Path(tmpdir(self, "repair-"))
        self.bin = self.root / "spike/node_modules/.bin"
        self.bin.mkdir(parents=True)
        self.calls, self.done, self.patched = [], [], []

    def repair(self, code=0, install=True, npm="/x/npm"):
        def run(argv, **kw):
            self.calls.append((argv, kw["cwd"]))
            if install:
                (self.bin / "codex-acp").write_text("")
            return types.SimpleNamespace(returncode=code, stderr="npm ERR! no network", stdout="")
        return repair.Repair(self.done.append, self.root, run, lambda: npm,
                             lambda root: self.patched.append(root))

    def ends(self, r):
        self.assertTrue(wait_for(lambda: r.snapshot()["state"] != "running"))
        return r.snapshot()

    def test_it_installs_the_locked_set_and_says_so(self):
        r = self.repair()
        self.assertTrue(repair.missing("codex", self.root))
        self.assertTrue(r.start("codex")["ok"])
        self.assertEqual(self.ends(r)["state"], "done")
        self.assertTrue(wait_for(lambda: self.done == ["codex"]))
        self.assertEqual(self.calls, [(["/x/npm", "install", "--no-audit", "--no-fund"],
                                       str(self.root / "spike"))])
        self.assertEqual(self.patched, [self.root])

    def test_a_failed_or_empty_install_is_not_done(self):
        for kw in ({"code": 1}, {"install": False}):
            for f in self.bin.iterdir():
                f.unlink()
            r = self.repair(**kw)
            r.start("codex")
            s = self.ends(r)
            self.assertEqual(s["state"], "failed", kw)
            self.assertIn("no network", s["why"])
        self.assertEqual(self.done, [])

    def test_what_it_will_not_do(self):
        self.assertFalse(self.repair().start("codex; rm -rf ~")["ok"])
        self.assertIn("Node.js", self.repair(npm=None).start("codex")["why"])
        with mock.patch("install_kind.is_homebrew", return_value=True):
            self.assertIn("Homebrew", self.repair().start("codex")["why"])
        self.assertEqual(self.calls, [])


class TheStopCard(unittest.TestCase):
    def test_the_page(self):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node absent: selftest_stops.mjs did NOT run")
        r = subprocess.run([node, str(HERE / "selftest_stops.mjs")], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
