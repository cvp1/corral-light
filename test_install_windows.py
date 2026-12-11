#!/usr/bin/env python3
"""Offline tests for install-windows.ps1, the WSL2 bootstrap.

PowerShell is not on the CI runners, so this pins what can be checked from
Linux: the Windows PowerShell 5.1 traps the script's header names, and the
two /etc/wsl.conf edits it hands to the distro (run here against sample files
with GNU sed, as Ubuntu would).    python3 test_install_windows.py"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "install-windows.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")


def _here_string(var):
    m = re.search(r"\$%s = @'\n(.*?)\n'@" % re.escape(var), TEXT, re.S)
    if not m:
        raise AssertionError(f"no single-quoted here-string ${var}")
    return m.group(1)


def _gnu_sed():
    if not shutil.which("sed"):
        return False
    r = subprocess.run(["sed", "--version"], capture_output=True, text=True)
    return r.returncode == 0 and "GNU" in r.stdout


class Static(unittest.TestCase):
    def test_plain_ascii(self):
        # 5.1 reads a BOM-less file in the local code page.
        bad = [i for i, ch in enumerate(TEXT) if ord(ch) > 126 or (ord(ch) < 32 and ch not in "\n\t")]
        self.assertEqual(bad, [], "non-ASCII or control characters (CRLF included)")

    def test_never_exits_the_callers_window(self):
        # Under `irm | iex`, exit closes the user's PowerShell.
        self.assertEqual(re.findall(r"(?m)^\s*exit\b", TEXT), [])
        self.assertIn('throw "Corral Light install stopped', TEXT)

    def test_no_empty_string_argument_to_wsl(self):
        # 5.1 drops "" on the way to a native program.
        for line in TEXT.splitlines():
            if "& $Wsl" in line or "& $wsl" in line:
                self.assertNotIn('""', line, line)

    def test_read_wsl_lowers_error_preference(self):
        body = TEXT[TEXT.index("function Read-Wsl"):TEXT.index("function Write-LfFile")]
        self.assertIn('$ErrorActionPreference = "Continue"', body)
        self.assertIn("2>&1", body)

    def test_interactive_wsl_calls_are_top_level(self):
        # Inside a function, native output is captured and prompts vanish; the
        # only wsl.exe call inside a function body is Read-Wsl's capture.
        funcs = re.findall(r"(?ms)^function [\w-]+.*?^}", TEXT)
        self.assertTrue(funcs)
        for f in funcs:
            if f.startswith("function Read-Wsl"):
                continue
            code = "\n".join(l for l in f.splitlines() if not l.lstrip().startswith("#"))
            self.assertNotIn("& $Wsl", code, f.splitlines()[0])

    def test_user_values_are_validated_before_reaching_the_distro(self):
        first_use = TEXT.index("# -- 1. Windows and WSL")
        for check in ("$Lanes -notmatch", "$Ref -notmatch", "$Distro -notmatch", "$Port -lt"):
            self.assertLess(TEXT.index(check), first_use, check)

    def test_keepalive_arguments_have_no_spaces(self):
        # Start-Process -ArgumentList does not quote items containing spaces.
        m = re.search(r"-ArgumentList @\(([^)]*)\)", _here_string("KeepPs1"))
        items = re.findall(r'"([^"]*)"', m.group(1))
        self.assertTrue(items)
        for it in items:
            self.assertNotIn(" ", it)

    def test_installs_the_same_ref_it_fetches(self):
        run = TEXT[TEXT.index('$run = @"'):]
        self.assertIn("export CORRAL_LIGHT_REF='$Ref'", run)
        self.assertIn("/$Repo/$Ref/install.sh", run)


@unittest.skipUnless(_gnu_sed(), "needs GNU sed, as in the WSL distro")
class WslConfEdits(unittest.TestCase):
    """Run the scripts the bootstrap writes into the distro against samples."""

    def _run(self, var, before, name=None):
        body = _here_string(var)
        if name:
            body = "\n".join(l for l in body.splitlines()
                             if not l.startswith(("adduser", "usermod"))).replace("__NAME__", name)
        with tempfile.TemporaryDirectory() as d:
            conf = Path(d) / "wsl.conf"
            conf.write_text(before)
            script = Path(d) / "s.sh"
            script.write_text(body.replace("f=/etc/wsl.conf", f"f={conf}") + "\n")
            r = subprocess.run(["sh", str(script)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return conf.read_text()

    def _section(self, text, name):
        m = re.search(r"(?ms)^\[%s\]\n(.*?)(?=^\[|\Z)" % name, text)
        return m.group(1) if m else None

    def test_systemd_on(self):
        for before in ("", "[boot]\ncommand=foo\n", "[boot]\nsystemd=false\n",
                       "[network]\nhostname=x\n", "[boot]\nsystemd=true\n"):
            after = self._run("sysd", before)
            self.assertEqual(after.count("systemd="), 1, after)
            self.assertIn("systemd=true", self._section(after, "boot"), after)
            if "hostname=x" in before:
                self.assertIn("hostname=x", self._section(after, "network"))
            if "command=foo" in before:
                self.assertIn("command=foo", self._section(after, "boot"))

    def test_already_on_is_untouched(self):
        before = "[boot]\nsystemd=true\n"
        self.assertEqual(self._run("sysd", before), before)

    def test_default_user(self):
        after = self._run("mk", "[boot]\nsystemd=true\n", name="pat")
        self.assertEqual(self._section(after, "user").strip(), "default=pat")
        after = self._run("mk", "[user]\ndefault=root\n[boot]\nsystemd=true\n", name="pat")
        self.assertEqual(self._section(after, "user").strip(), "default=pat")
        self.assertNotIn("default=root", after)
        self.assertIn("systemd=true", self._section(after, "boot"))


if __name__ == "__main__":
    unittest.main()
