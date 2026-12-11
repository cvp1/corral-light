#!/usr/bin/env python3
"""Offline tests for `corral-light launch` (launch.py) and the browser side
of the pre-approved pairing code.    python3 test_launch.py"""
import io
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import auth      # noqa: E402
import launch    # noqa: E402


class _TempState(unittest.TestCase):
    """auth binds its paths at import; point them at a scratch dir per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="corral-launch-", dir=str(HERE))
        base = Path(self.tmp.name)
        self._saved = (auth.STATE, auth.KEYFILE, auth.LOCKFILE, auth.PAIRFILE)
        auth.STATE, auth.KEYFILE = base, base / "session.key"
        auth.LOCKFILE, auth.PAIRFILE = base / "pair.lock", base / "pairing.json"

    def tearDown(self):
        auth.STATE, auth.KEYFILE, auth.LOCKFILE, auth.PAIRFILE = self._saved
        self.tmp.cleanup()


class PairedUrl(_TempState):
    def test_code_is_approved_single_use_and_claimable(self):
        url = launch.paired_url("http://127.0.0.1:8098")
        m = re.fullmatch(r"http://127\.0\.0\.1:8098/#pair=([A-Z0-9]{3}-[A-Z0-9]{3})", url)
        self.assertIsNotNone(m, url)
        code = m.group(1)
        tok, status = auth.claim(code)
        self.assertEqual(status, "ok")
        self.assertEqual(auth.verify(tok), "owner")
        # Single use: the same code claims as expired the second time.
        self.assertEqual(auth.claim(code), (None, "expired"))

    def test_mint_limit_surfaces_as_exit_3(self):
        with mock.patch.object(launch, "hub_alive", return_value=True), \
             mock.patch.object(auth, "new_code", side_effect=auth.TooMany("x")):
            err = io.StringIO()
            with redirect_stderr(err):
                rc = launch.main(["--print"])
        self.assertEqual(rc, 3)
        self.assertIn("pairing code", err.getvalue())


class HubUrl(unittest.TestCase):
    def test_default_and_overrides(self):
        self.assertEqual(launch.hub_url({}), "http://127.0.0.1:8098")
        self.assertEqual(launch.hub_url({"CORRAL_LIGHT_URL": "http://h:1/"}), "http://h:1")
        self.assertEqual(launch.hub_url({"CORRAL_LIGHT_PORT": "8099"}), "http://127.0.0.1:8099")
        # Bound to every interface: the browser still dials loopback.
        self.assertEqual(launch.hub_url({"CORRAL_LIGHT_BIND": "0.0.0.0"}), "http://127.0.0.1:8098")

    def test_print_mode_prints_url_and_opens_nothing(self):
        with mock.patch.object(launch, "hub_alive", return_value=True), \
             mock.patch.object(launch, "paired_url", return_value="http://127.0.0.1:8098/#pair=ABC-DEF"), \
             mock.patch.object(launch.subprocess, "Popen") as popen:
            out = io.StringIO()
            with redirect_stdout(out):
                rc = launch.main(["--print"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "http://127.0.0.1:8098/#pair=ABC-DEF")
        popen.assert_not_called()

    def test_hub_down_is_exit_2_with_the_start_command(self):
        with mock.patch.object(launch, "hub_alive", return_value=False):
            err = io.StringIO()
            with redirect_stderr(err):
                rc = launch.main(["--print", "--url", "http://127.0.0.1:1"])
        self.assertEqual(rc, 2)
        self.assertIn("corral-light serve", err.getvalue())

    def test_opener_that_fails_fast_is_exit_4_with_the_url(self):
        fake = mock.Mock(); fake.wait.return_value = 1
        with mock.patch.object(launch, "hub_alive", return_value=True), \
             mock.patch.object(launch, "paired_url", return_value="http://127.0.0.1:8098/#pair=ABC-DEF"), \
             mock.patch.object(launch, "opener", return_value=["/usr/bin/xdg-open"]), \
             mock.patch.object(launch.subprocess, "Popen", return_value=fake):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = launch.main([])
        self.assertEqual(rc, 4)
        self.assertIn("#pair=ABC-DEF", out.getvalue())

    def test_no_display_means_no_opener(self):
        self.assertIsNone(launch.opener(platform="linux", env={}))
        with mock.patch.object(launch.shutil, "which", side_effect=lambda n: "/usr/bin/xdg-open" if n == "xdg-open" else None):
            self.assertEqual(launch.opener(platform="linux", env={"DISPLAY": ":0"}), ["/usr/bin/xdg-open"])


class WindowsUnderWsl(unittest.TestCase):
    """Under WSL the browser lives on the Windows side: xdg-open there opens
    nothing (or a Linux browser nobody installed), so the opener must hand the
    URL to Windows instead."""

    def _which(self, present):
        return lambda n: present.get(n)

    def test_kernel_release_decides_wsl(self):
        for text, want in (("5.15.167.4-microsoft-standard-WSL2\n", True),
                           ("4.4.0-19041-Microsoft\n", True),
                           ("6.8.0-45-generic\n", False)):
            with mock.patch("builtins.open", mock.mock_open(read_data=text)):
                self.assertIs(launch.is_wsl(), want, text)
        with mock.patch("builtins.open", side_effect=OSError("no /proc")):
            self.assertFalse(launch.is_wsl())

    def test_wslview_preferred_even_without_a_display(self):
        w = self._which({"wslview": "/usr/bin/wslview", "rundll32.exe": "/mnt/c/W/rundll32.exe",
                         "xdg-open": "/usr/bin/xdg-open"})
        with mock.patch.object(launch.shutil, "which", side_effect=w):
            self.assertEqual(launch.opener(platform="linux", env={"DISPLAY": ":0"}, wsl=True),
                             ["/usr/bin/wslview"])

    def test_rundll32_when_no_wslview(self):
        w = self._which({"rundll32.exe": "/mnt/c/WINDOWS/system32/rundll32.exe"})
        with mock.patch.object(launch.shutil, "which", side_effect=w):
            self.assertEqual(launch.opener(platform="linux", env={}, wsl=True),
                             ["/mnt/c/WINDOWS/system32/rundll32.exe", "url.dll,FileProtocolHandler"])

    def test_rundll32_found_at_its_fixed_path_when_windows_path_is_not_appended(self):
        with mock.patch.object(launch.shutil, "which", return_value=None), \
             mock.patch.object(launch.os.path, "isfile", side_effect=lambda p: p == launch.WIN_RUNDLL32):
            self.assertEqual(launch.opener(platform="linux", env={}, wsl=True),
                             [launch.WIN_RUNDLL32, "url.dll,FileProtocolHandler"])

    def test_wsl_without_interop_falls_back_to_the_linux_rules(self):
        # Negative control: nothing Windows-side reachable → same as plain Linux.
        with mock.patch.object(launch.shutil, "which", return_value=None), \
             mock.patch.object(launch.os.path, "isfile", return_value=False):
            self.assertIsNone(launch.opener(platform="linux", env={}, wsl=True))

    def test_plain_linux_never_reaches_for_windows(self):
        w = self._which({"wslview": "/usr/bin/wslview", "rundll32.exe": "/x/rundll32.exe"})
        with mock.patch.object(launch.shutil, "which", side_effect=w):
            self.assertIsNone(launch.opener(platform="linux", env={}, wsl=False))

    def test_success_under_wsl_still_prints_the_paired_url(self):
        # The hand-off to Windows cannot be observed from here, so the URL is
        # always printed as the fallback.
        fake = mock.Mock(); fake.wait.return_value = 0
        with mock.patch.object(launch, "hub_alive", return_value=True), \
             mock.patch.object(launch, "paired_url", return_value="http://127.0.0.1:8098/#pair=ABC-DEF"), \
             mock.patch.object(launch, "opener", return_value=["/usr/bin/wslview"]), \
             mock.patch.object(launch, "is_wsl", return_value=True), \
             mock.patch.object(launch.subprocess, "Popen", return_value=fake):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = launch.main([])
        self.assertEqual(rc, 0)
        self.assertIn("#pair=ABC-DEF", out.getvalue())

    def test_success_elsewhere_keeps_the_code_off_the_terminal(self):
        fake = mock.Mock(); fake.wait.return_value = 0
        with mock.patch.object(launch, "hub_alive", return_value=True), \
             mock.patch.object(launch, "paired_url", return_value="http://127.0.0.1:8098/#pair=ABC-DEF"), \
             mock.patch.object(launch, "opener", return_value=["/usr/bin/xdg-open"]), \
             mock.patch.object(launch, "is_wsl", return_value=False), \
             mock.patch.object(launch.subprocess, "Popen", return_value=fake):
            out = io.StringIO()
            with redirect_stdout(out):
                launch.main([])
        self.assertNotIn("#pair=", out.getvalue())


class BrowserSide(unittest.TestCase):
    """The static page must consume ?pair= once and only accept a code shape."""

    def test_app_js_reads_and_strips_the_param(self):
        js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/^#pair=([^&]*)$/.exec(location.hash", js)
        self.assertIn("history.replaceState(null, '', location.pathname + location.search)", js)
        self.assertIn("/^[A-Z0-9]{3}-[A-Z0-9]{3}$/", js)
        # The preset path must still poll claim, never mint a second code.
        self.assertIn("const preset = presetPairCode();", js)

    def test_wrapper_dispatches_launch(self):
        sh = (HERE / "corral-light").read_text(encoding="utf-8")
        self.assertIn('launch) shift; exec "$PY" "$D/launch.py" "$@" ;;', sh)


if __name__ == "__main__":
    unittest.main()
