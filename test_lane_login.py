#!/usr/bin/env python3
"""Sign in to any assistant from the wall: the background login, the child that
runs it, its routes, and the panes it brings back.

    python3 test_lane_login.py
"""
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state("light-lane-login-")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import claude_login                                               # noqa: E402
import lane_login                                                 # noqa: E402


def wait_for(cond, t=10):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.03)
    return False


def gone(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


class BackgroundLogin(unittest.TestCase):
    """Real children, real exit codes; `/bin/sh` stands in for the vendor."""

    def setUp(self):
        self.tmp = Path(tmpdir(self, "bg-login-"))
        self.ref, self.ok, self.won = 1, True, []
        p = mock.patch.object(claude_login, "LOGIN_POLL_S", 0.03)
        p.start()
        self.addCleanup(p.stop)

    def login(self, script, **kw):
        kw.setdefault("refresh_expiry", lambda: self.ref)
        L = claude_login.Login(
            self.tmp, on_success=lambda: self.won.append(1), claude="/bin/sh",
            lane="codex", label="ChatGPT", command="codex login",
            status=lambda b: self.ok, can_open=kw.pop("can_open", lambda: True),
            background=lambda: ["/bin/sh", "-c", script], **kw)
        self.addCleanup(lambda: L._stop(L.proc))
        return L

    def ends(self, L):
        self.assertTrue(wait_for(lambda: L.snapshot()["state"] != "running"), L.snapshot())
        return L.snapshot()["state"]

    def test_success_needs_the_exit_the_credential_and_the_vendors_word(self):
        L = self.login("sleep 0.2; exit 0")
        self.assertTrue(L.start("browser", local=True)["ok"])
        self.ref = 2
        self.assertEqual(self.ends(L), "signed-in")
        self.assertTrue(wait_for(lambda: self.won == [1]))
        self.assertFalse(L.script.exists())         # no terminal wrapper

    def test_each_missing_fact_is_not_a_sign_in(self):
        for name, script, ref, ok in (("exit", "sleep 0.2; exit 1", 2, True),
                                      ("credential", "sleep 0.2", 1, True),
                                      ("vendor", "sleep 0.2", 2, False)):
            with self.subTest(name):
                self.ref, self.ok = 1, ok
                L = self.login(script)
                L.start("browser", local=True)
                self.ref = ref
                self.assertEqual(self.ends(L), "check-status")
        self.assertEqual(self.won, [])

    def test_a_lane_with_no_readable_credential_rests_on_the_other_two(self):
        L = self.login("exit 0", refresh_expiry=False)
        L.start("browser", local=True)
        self.assertEqual(self.ends(L), "signed-in")

    def test_cancel_ends_the_child_and_a_new_start_needs_no_wait(self):
        L = self.login("sleep 60")
        L.start("browser", local=True)
        pid = L.proc.pid
        self.assertEqual(L.start("browser", local=True)["state"], "running")
        self.assertEqual(L.proc.pid, pid)           # the second click started nothing
        self.assertTrue(L.cancel("browser")["ok"])
        self.assertTrue(wait_for(lambda: gone(pid)))
        time.sleep(0.1)                             # the watch must not re-judge it
        self.assertEqual(L.snapshot()["state"], "cancelled")
        self.assertTrue(L.start("browser", local=True)["ok"])
        self.assertEqual(self.won, [])

    def test_an_abandoned_sign_in_is_stopped_at_the_limit(self):
        with mock.patch.object(claude_login, "LOGIN_WATCH_S", 0.2):
            L = self.login("sleep 60")
            L.start("browser", local=True)
            self.assertEqual(self.ends(L), "gave-up")
            self.assertTrue(wait_for(lambda: gone(L.proc.pid)))

    def test_no_display_or_a_remote_click_starts_nothing(self):
        for kw, local in (({"can_open": lambda: False}, True), ({}, False)):
            L = self.login("exit 0", **kw)
            r = L.start("browser", local=local)
            self.assertEqual(r["state"], "refused")
            self.assertIn("codex login", r["why"])
            self.assertIsNone(L.proc)


class TheChild(unittest.TestCase):
    """`lane_login.py run <lane>`, for real, over a stand-in vendor CLI."""

    def setUp(self):
        self.tmp = Path(tmpdir(self, "lane-child-"))
        self.out = self.tmp / "saw"
        self.cli = self.tmp / "claude"

    def spawn(self, body):
        self.cli.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        self.cli.chmod(0o755)
        env = dict(os.environ, CORRAL_CLAUDE_BIN=str(self.cli), NO_BROWSER="1",
                   ANTHROPIC_API_KEY="must-not-arrive")
        return subprocess.Popen(
            [sys.executable, str(HERE / "lane_login.py"), "run", "claude"], env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)

    def test_it_runs_the_vendors_login_and_keeps_its_exit_code(self):
        p = self.spawn(f'echo "$*|$ANTHROPIC_API_KEY|$NO_BROWSER" > {self.out}; exit 7')
        self.assertEqual(p.wait(timeout=15), 7)
        self.assertEqual(self.out.read_text().strip(), "auth login||")

    def test_stopping_it_stops_the_vendor(self):
        p = self.spawn(f"echo $$ > {self.out}; exec sleep 60")
        self.assertTrue(wait_for(lambda: self.out.exists() and self.out.read_text().strip()))
        claude_login.Login._stop(p)
        self.assertTrue(wait_for(lambda: gone(int(self.out.read_text()))))

    def test_a_cancelled_grok_sign_in_keeps_the_old_login(self):
        """`grok login` wipes auth.json as it starts."""
        home = self.tmp / "grok"
        home.mkdir()
        auth, old = home / "auth.json", '{"s": {"access_token": "old"}}'
        env = dict(os.environ, CORRAL_GROK_HOME=str(home), CORRAL_GROK_BIN=str(self.cli))
        env.pop("AIOS_GROK_BIN", None)

        def run(body):
            auth.write_text(old, encoding="utf-8")
            self.cli.write_text(f"#!/bin/sh\necho '{{}}' > {auth}\n{body}\n", encoding="utf-8")
            self.cli.chmod(0o755)
            return subprocess.Popen([sys.executable, str(HERE / "lane_login.py"), "run", "grok"],
                                    env=env, stdin=subprocess.DEVNULL, start_new_session=True)
        p = run("exec sleep 60")
        self.assertTrue(wait_for(lambda: auth.read_text().strip() == "{}"))
        claude_login.Login._stop(p)
        self.assertEqual(auth.read_text(), old)
        # A finished one keeps the NEW login: the old must not come back over it.
        new = '{"s": {"access_token": "new"}}'
        self.assertEqual(run(f"echo '{new}' > {auth}").wait(timeout=15), 0)
        self.assertEqual(auth.read_text().strip(), new)
        self.assertEqual([f.name for f in home.iterdir()], ["auth.json"])

    def test_an_unknown_lane_is_refused(self):
        self.assertEqual(lane_login.main(["run", "nope"]), 2)

    def test_every_lane_with_its_own_login_has_a_row(self):
        """A lane added to OWN_LOGIN_LANES without a row would offer a button
        whose route answers 404."""
        import sessions
        self.assertEqual(set(lane_login.LANES), {"claude", *sessions.OWN_LOGIN_LANES})


class LaneRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import auth
        import hub
        from http.server import ThreadingHTTPServer
        cls.hub = hub
        cls.cookie = f"{hub.COOKIE}={auth.mint()}"
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
        cls.srv.daemon_threads = True
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.calls = []
        fake = lambda lane: types.SimpleNamespace(             # noqa: E731
            start=lambda who, local: self.calls.append((lane, who, local)) or
            {"ok": local, "state": "running" if local else "refused", "why": ""},
            cancel=lambda who: self.calls.append((lane, "cancel")) or {"ok": True})
        p = mock.patch.object(self.hub, "LOGINS", {k: fake(k) for k in lane_login.LANES})
        p.start()
        self.addCleanup(p.stop)

    def post(self, path, body, cookie=True, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        h = {"Content-Type": "application/json", **headers}
        if cookie:
            h["Cookie"] = self.cookie
        c.request("POST", path, json.dumps(body), h)
        return c.getresponse().status

    def test_the_named_lane_starts_and_no_other(self):
        self.assertEqual(self.post("/api/lane/login", {"lane": "grok", "from": "settings"}), 200)
        self.assertEqual(self.calls, [("grok", "browser (settings)", True)])

    def test_unpaired_unknown_and_remote_start_nothing_here(self):
        self.assertEqual(self.post("/api/lane/login", {"lane": "grok"}, cookie=False), 401)
        self.assertEqual(self.post("/api/lane/login", {"lane": "nope"}), 404)
        self.assertEqual(self.calls, [])
        away = {"X-Forwarded-For": "100.64.0.9"}
        self.assertEqual(self.post("/api/lane/login", {"lane": "grok"}, **away), 403)
        self.assertEqual(self.calls, [("grok", "browser", False)])
        self.assertEqual(self.post("/api/lane/login/cancel", {"lane": "grok"}, **away), 403)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.post("/api/lane/login/cancel", {"lane": "grok"}), 200)
        self.assertEqual(self.calls[-1], ("grok", "cancel"))


class OwnLoginResume(unittest.TestCase):
    def test_only_the_panes_that_lanes_login_killed_come_back(self):
        import sessions

        def pane(**kw):
            p = types.SimpleNamespace(id="x", state="dead", dead_sign_in="codex",
                                      acp_session="s", notes=[], **{})
            p.__dict__.update(kw)
            p.resume = lambda: setattr(p, "state", "ready")
            p.emit = lambda k, d: p.notes.append(d["text"])
            return p
        hit = pane(id="hit")
        others = [pane(id="grok", dead_sign_in="grok"), pane(id="crash", dead_sign_in=None),
                  pane(id="live", state="busy")]
        mgr = types.SimpleNamespace(panes={p.id: p for p in [hit, *others]}, AUTO_RESUME_MAX=8)
        self.assertEqual(sessions.Manager.resume_signed_in(mgr, "codex"), ["hit"])
        self.assertIn("not sent", hit.notes[0])
        self.assertEqual([p.state for p in others], ["dead", "dead", "busy"])


if __name__ == "__main__":
    unittest.main()
