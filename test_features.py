"""Feature switches (features.py) and their hub routes."""
import http.client
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

# Before anything imports sessions or hub (STATE binds at import): never the live store.
from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state()

import features  # noqa: E402


class TheSwitchFile(unittest.TestCase):
    def setUp(self):
        self.path = Path(tmpdir(self, "corral-feat-")) / "features-off.json"

    def test_missing_file_means_everything_on(self):
        self.assertEqual(features.off(self.path), {})
        self.assertTrue(all(f["on"] for f in features.listing(self.path)))

    def test_off_then_on_round_trips(self):
        features.set_on("transcripts", False, "trial", self.path)
        self.assertEqual(features.off(self.path), {"transcripts": "trial"})
        self.assertEqual(features.gated("/api/session/search", self.path), "transcripts")
        features.set_on("transcripts", True, path=self.path)
        self.assertEqual(features.off(self.path), {})
        self.assertIsNone(features.gated("/api/session/search", self.path))

    def test_prefix_covers_the_plural_route(self):
        features.set_on("worktrees", False, path=self.path)
        self.assertEqual(features.gated("/api/session/worktrees", self.path), "worktrees")
        self.assertEqual(features.gated("/api/session/worktree/commit", self.path), "worktrees")
        self.assertIsNone(features.gated("/api/session/new", self.path))

    def test_switch_route_is_never_gated(self):
        self.path.write_text(json.dumps({"off": list(features.FEATURES)}))
        self.assertIsNone(features.gated("/api/features", self.path))

    def test_unknown_names_are_ignored(self):
        self.path.write_text(json.dumps({"off": {"nope": "x", "port": "y"}}))
        self.assertEqual(features.off(self.path), {"port": "y"})
        with self.assertRaises(ValueError):
            features.set_on("nope", False, path=self.path)

    def test_unreadable_file_switches_nothing_off_and_is_never_overwritten(self):
        self.path.write_text("{not json")
        self.assertEqual(features.off(self.path), {})
        with self.assertRaises(ValueError):
            features.set_on("port", False, path=self.path)
        self.assertEqual(self.path.read_text(), "{not json")


class TheStateFields(unittest.TestCase):
    """The full state names what is off and drops an off feature's data."""

    def test_state_reports_switched_off_features(self):
        import hub
        path = Path(tmpdir(self, "corral-feat-st-")) / "features-off.json"
        base = {"schedule": [{"id": "j1"}], "moduleNotices": [{"n": 1}]}
        out = hub.feature_fields(dict(base), path)
        self.assertEqual(out["featuresOff"], [])                 # control: all on
        self.assertEqual(out["schedule"], [{"id": "j1"}])
        self.assertEqual(out["moduleNotices"], [{"n": 1}])
        features.set_on("port", False, path=path)
        features.set_on("schedule", False, path=path)
        features.set_on("modules", False, path=path)
        out = hub.feature_fields(dict(base), path)
        self.assertEqual(out["featuresOff"], ["modules", "port", "schedule"])
        self.assertEqual(out["schedule"], [])
        self.assertIsNone(out["moduleNotices"])

    def test_the_full_state_route_calls_it(self):
        src = (Path(__file__).resolve().parent / "hub.py").read_text()
        route = src[src.index('if p == "/api/state":'):src.index('if p == "/api/stream":')]
        self.assertIn("feature_fields(out)", route)


class TheHubRoutes(unittest.TestCase):
    """A switched-off feature's route answers 404 naming it; on again, it serves."""

    def setUp(self):
        cfg = tmpdir(self, "corral-feat-cfg-")
        self._env = unittest.mock.patch.dict(os.environ, {"CORRAL_LIGHT_CONFIG_DIR": cfg})
        self._env.start()
        self.addCleanup(self._env.stop)
        import auth
        import hub
        from http.server import ThreadingHTTPServer
        self.cookie = f"{hub.COOKIE}={auth.mint()}"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, cookie=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        h, raw = {}, None
        if body is not None:
            raw = json.dumps(body).encode()
            h.update({"Content-Type": "application/json", "Content-Length": str(len(raw))})
        if cookie:
            h["Cookie"] = self.cookie
        c.request(method, path, body=raw, headers=h)
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def test_switch_off_gates_the_route_and_on_restores_it(self):
        st, d = self.req("GET", "/api/features")
        self.assertEqual(st, 200)
        self.assertIn("transcripts", [f["name"] for f in d["features"]])
        st, _ = self.req("GET", "/api/session/search?q=x")
        self.assertNotEqual(st, 404)                       # control: served while on
        st, d = self.req("POST", "/api/features", {"name": "transcripts", "on": False})
        self.assertEqual(st, 200)
        st, d = self.req("GET", "/api/session/search?q=x")
        self.assertEqual(st, 404)
        self.assertEqual(d.get("feature"), "transcripts")
        self.req("POST", "/api/features", {"name": "transcripts", "on": True})
        st, _ = self.req("GET", "/api/session/search?q=x")
        self.assertNotEqual(st, 404)

    def test_switches_need_a_paired_browser(self):
        st, _ = self.req("GET", "/api/features", cookie=False)
        self.assertEqual(st, 401)
        st, _ = self.req("POST", "/api/features", {"name": "port", "on": False}, cookie=False)
        self.assertEqual(st, 401)
        self.assertTrue(features.is_on("port"))

    def test_unknown_feature_is_a_400(self):
        st, d = self.req("POST", "/api/features", {"name": "nope", "on": False})
        self.assertEqual(st, 400)


class TheWallHidesSwitchedOffFeatures(unittest.TestCase):
    """Every switchable feature has a hiding rule, and the page only marks real ones."""
    STATIC = Path(__file__).resolve().parent / "static"

    def test_every_feature_is_hidden_somewhere(self):
        import re
        css = (self.STATIC / "style.css").read_text()
        js = (self.STATIC / "app.js").read_text()
        html = (self.STATIC / "index.html").read_text()
        for name in features.FEATURES:
            self.assertIn(f'.feat-off-{name} [data-feat="{name}"]', css, name)
            self.assertTrue(f"featOn('{name}')" in js or f'data-feat="{name}"' in html, name)
        marked = set(re.findall(r'data-feat="([^"]+)"', html))
        self.assertTrue(marked)
        self.assertLessEqual(marked, set(features.FEATURES))


if __name__ == "__main__":
    unittest.main()
