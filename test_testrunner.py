#!/usr/bin/env python3
"""The test runner behind the review card's badge (docs/test-runner-plan.md).

F3, F6 and F7 from the plan's §3 ship here as unit tests, each with a check
that fails when the guard is taken away:

  F3  TheCommand   a config whose argv[0] is ./run is refused
  F6  TheLog       1 GiB of output: the hub's memory does not grow with it
  F7  TheTree      a link out of the tree: neither export nor cleanup follows

TheQueue and TheBadge drive the runner and the Manager with a plain backend
(no sandbox), so they run on any host. TheSandbox is the real thing, on a
Mac that has it: the self-check with its two negative controls, and one run
end to end.

    python3 -m unittest test_testrunner -v   (also collected by test_corral_light.py)
"""
import inspect
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state("corral-light-trn-")

import module_sandbox as msb                                      # noqa: E402
import testrunner as trn                                          # noqa: E402
import worktrees as wt                                            # noqa: E402
from test_resilience import wait_for                              # noqa: E402
from test_worktrees import LifecycleCase                          # noqa: E402

PY = os.path.realpath(sys.executable)
GIB = 1 << 30


def cmd(*argv, **over):
    return trn.validate(dict({"argv": [PY, *argv]}, **over))


class Plain:
    """A backend with no sandbox: a plain scratch dir, the argv as given.
    For driving the reader, the queue and the cleanup; never in the hub."""

    def __init__(self, root):
        self.root, self.destroyed = str(root), []

    def available(self):
        return (True, "")

    def prepare(self, run_id, c):
        scratch = os.path.join(self.root, run_id)
        ctx = {"id": run_id, "scratch": scratch}
        for name, short in (("tree", "t"), ("home", "h"), ("tmp", "tmp")):
            ctx[name] = os.path.join(scratch, short)
            os.makedirs(ctx[name])
        return ctx

    def argv(self, ctx, c):
        return list(c["argv"])

    def preexec(self, c):
        return None

    def confirm(self, ctx, proc):
        return True

    def reap(self, ctx):
        return []

    def destroy(self, ctx):
        self.destroyed.append(ctx["id"])
        return trn.rmtree_nofollow(ctx["scratch"])

    def janitor(self):
        pass


def no_tree(dest, cap):
    return dest


# ── F3: where the command comes from ─────────────────────────────────────

class TheCommand(unittest.TestCase):

    def setUp(self):
        self.cfg = Path(tmpdir(self, "trn-cfg-")) / "test-commands.json"
        self.repo = os.path.realpath(tmpdir(self, "trn-repo-"))

    def write(self, spec, repo=None):
        self.cfg.write_text(json.dumps({"repos": {repo or self.repo: spec}}))
        os.utime(self.cfg, ns=(time.time_ns(), time.time_ns()))

    def test_F3_dot_slash_run_is_refused(self):
        for argv0 in ("./run", "run", "pytest", "bin/test", "../x"):
            with self.assertRaises(trn.ConfigError, msg=argv0) as cm:
                trn.validate({"argv": [argv0]})
            self.assertIn("absolute", str(cm.exception))
        # The control: the same shape with an absolute interpreter is taken,
        # so the refusal above is about the path, not the entry.
        self.assertEqual(trn.validate({"argv": [PY, "run"]})["argv"], [PY, "run"])

    def test_F3_holds_through_the_config_file_and_the_manager_sees_it(self):
        self.write({"argv": ["./run"]})
        with self.assertRaises(trn.ConfigError):
            trn.command_for(self.repo, self.cfg)
        self.write({"argv": [PY, "-m", "unittest"]})
        self.assertEqual(trn.command_for(self.repo, self.cfg)["argv"][0], PY)

    def test_a_shell_string_is_refused(self):
        with self.assertRaises(trn.ConfigError) as cm:
            trn.validate({"argv": f"{PY} -m unittest"})
        self.assertIn("never a shell string", str(cm.exception))

    def test_argv0_inside_scratch_is_refused(self):
        root = Path(tmpdir(self, "trn-scr-"))
        exe = root / "run1" / "t" / "run"
        exe.parent.mkdir(parents=True)
        shutil.copy(PY, exe)
        with mock.patch.dict(os.environ, {"CORRAL_TEST_SCRATCH_ROOT": str(root)}):
            with self.assertRaises(trn.ConfigError) as cm:
                trn.validate({"argv": [str(exe)]})
            self.assertIn("scratch", str(cm.exception))
            # A link from outside into scratch is the same file: refused too.
            link = Path(tmpdir(self, "trn-lnk-")) / "run"
            link.symlink_to(exe)
            with self.assertRaises(trn.ConfigError):
                trn.validate({"argv": [str(link)]})
            with self.assertRaises(trn.ConfigError):
                trn.validate({"argv": [PY], "path": [str(root / "run1" / "t")]})
        self.assertEqual(trn.validate({"argv": [str(exe)]})["argv"], [str(exe)])   # control

    def test_argv0_must_be_plain_and_executable(self):
        d = Path(tmpdir(self, "trn-x-"))
        (d / "notexec").write_text("#!/bin/sh\n")
        for bad in (str(d / "missing"), str(d / "notexec"), str(d), f"{d}/../{d.name}/x"):
            with self.assertRaises(trn.ConfigError, msg=bad):
                trn.validate({"argv": [bad]})

    def test_the_timeout_has_a_ceiling(self):
        self.assertEqual(cmd()["timeout"], trn.DEFAULT_TIMEOUT_S)
        self.assertEqual(cmd(timeout=99999)["timeout"], trn.MAX_TIMEOUT_S)
        self.assertEqual(cmd(timeout=30)["timeout"], 30)
        for bad in (0, -5, "180", True, None):
            with self.assertRaises(trn.ConfigError, msg=repr(bad)):
                cmd(timeout=bad)

    def test_the_hub_sets_home_tmpdir_and_path(self):
        for k in ("HOME", "TMPDIR", "PATH"):
            with self.assertRaises(trn.ConfigError, msg=k):
                cmd(env={k: "/x"})
        self.assertEqual(cmd(env={"CI": "1"})["env"], {"CI": "1"})
        with self.assertRaises(trn.ConfigError):
            cmd(path=["relative/bin"])

    def test_a_toolchain_never_exposes_home_secrets_or_caches(self):
        home = Path(tmpdir(self, "trn-home-"))
        for d in (".ssh", ".cargo/registry", "tools/py", ".config/x", "go/pkg/mod"):
            (home / d).mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            for bad in ("/", str(home), str(home.parent), str(home / ".ssh"),
                        str(home / ".cargo"), str(home / ".cargo" / "registry"),
                        str(home / ".config" / "x"), str(home / "go" / "pkg" / "mod"),
                        str(home / "go"), "relative", str(home / "missing")):
                with self.assertRaises(trn.ConfigError, msg=bad):
                    cmd(toolchains=[bad])
            # Named by the operator and holding no secret: taken (D3).
            real = os.path.realpath(home / "tools" / "py")
            self.assertEqual(cmd(toolchains=[str(home / "tools" / "py")])["toolchains"], [real])

    def test_the_command_is_keyed_by_the_repository_path_on_this_host(self):
        self.write({"argv": [PY]})
        self.assertIsNotNone(trn.command_for(self.repo, self.cfg))
        self.assertIsNone(trn.command_for(tmpdir(self, "trn-other-"), self.cfg))
        self.assertIsNone(trn.command_for(self.repo, self.cfg.with_name("absent.json")))

    def test_an_unreadable_config_configures_nothing_and_says_so(self):
        self.cfg.write_text("{not json")
        with self.assertRaises(trn.ConfigError) as cm:
            trn.command_for(self.repo, self.cfg)
        self.assertIn("unreadable", str(cm.exception))

    def test_D5_the_key_moves_with_every_part(self):
        a = cmd("-m", "unittest")
        base = trn.result_key(self.repo, "t" * 40, a)
        self.assertEqual(base, trn.result_key(self.repo, "t" * 40, cmd("-m", "unittest")))
        self.assertNotEqual(base, trn.result_key(self.repo, "u" * 40, a))
        self.assertNotEqual(base, trn.result_key(self.repo + "x", "t" * 40, a))
        self.assertNotEqual(base, trn.result_key(self.repo, "t" * 40, cmd("-m", "pytest")))
        self.assertNotEqual(base, trn.result_key(self.repo, "t" * 40, cmd("-m", "unittest",
                                                                         timeout=10)))
        with mock.patch.object(msb, "TEST_PROFILE_VERSION", msb.TEST_PROFILE_VERSION + 1):
            self.assertNotEqual(base, trn.result_key(self.repo, "t" * 40, a))


# ── F6: the log ──────────────────────────────────────────────────────────

SPEW = ("import sys\nb = b'x' * 65536\nw = sys.stdout.buffer.write\n"
        "for _ in range(int(sys.argv[1]) // 65536): w(b)\n")


class TheLog(unittest.TestCase):

    def test_a_short_log_is_kept_whole(self):
        s = trn.HeadTail(head=8, tail=8)
        for part in (b"abc", b"defgh", b"ijklmnop"):
            s.feed(part)
        self.assertEqual(s.render(), b"abcdefghijklmnop")
        self.assertEqual(s.dropped, 0)

    def test_a_long_log_keeps_its_head_and_tail_and_says_what_went(self):
        s = trn.HeadTail(head=4, tail=4)
        data = bytes(range(65, 91)) * 40                # 1040 bytes
        for i in range(0, len(data), 7):
            s.feed(data[i:i + 7])
        out = s.render()
        self.assertTrue(out.startswith(data[:4]) and out.endswith(data[-4:]))
        self.assertIn(f"[{len(data) - 8} bytes left out]".encode(), out)
        self.assertEqual(s.total, len(data))

    def run_spew(self, n, timeout=120):
        back = Plain(tmpdir(self, "trn-f6-"))
        return trn.execute(cmd("-c", SPEW, str(n), timeout=timeout), no_tree, None, back)

    def test_F6_a_gibibyte_of_output_does_not_grow_the_hub(self):
        tracemalloc.start()
        try:
            res = self.run_spew(GIB)
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(res["state"], "passed", res["error"])
        self.assertEqual(res["logBytes"], GIB)          # all of it was read, none kept back
        self.assertTrue(res["truncated"])
        self.assertLessEqual(len(res["log"]), trn.LOG_HEAD + trn.LOG_TAIL + 64)
        self.assertLess(peak, 8 << 20, f"peak {peak} bytes while reading 1 GiB")

    def test_F6_control_an_uncapped_reader_is_seen_growing(self):
        """The same measurement on a reader with no cap must see the growth,
        or the test above could not fail."""
        n = 64 << 20
        real = trn.HeadTail
        with mock.patch.object(trn, "HeadTail", lambda: real(tail=GIB)):
            tracemalloc.start()
            try:
                res = self.run_spew(n)
                _now, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        self.assertEqual(res["logBytes"], n)
        self.assertGreater(peak, n // 2)

    def test_a_timeout_ends_the_run_and_keeps_what_it_said(self):
        back = Plain(tmpdir(self, "trn-to-"))
        t = time.monotonic()
        res = trn.execute(cmd("-u", "-c", "import time; print('started'); time.sleep(60)",
                              timeout=1), no_tree, None, back)
        self.assertEqual(res["state"], "timed_out")
        self.assertIn(b"started", res["log"])
        self.assertLess(time.monotonic() - t, 20)
        self.assertEqual(len(back.destroyed), 1)

    def test_D7_a_survivor_holding_the_pipe_cannot_hang_the_reader(self):
        """The leader exits at once; a child in its own session keeps the
        pipe open. The plain backend cannot reap it, which is the point:
        the reader must still return."""
        hold = ("import subprocess, sys\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'],"
                " start_new_session=True)\nprint('leader done')\n")
        t = time.monotonic()
        res = trn.execute(cmd("-c", hold, timeout=60), no_tree, None,
                          Plain(tmpdir(self, "trn-hold-")))
        self.assertLess(time.monotonic() - t, trn.DRAIN_GRACE_S + 5)
        self.assertEqual(res["state"], "passed", res["error"])
        self.assertIn(b"leader done", res["log"])

    def test_a_nonzero_exit_is_failed_and_carries_the_code(self):
        res = trn.execute(cmd("-c", "import sys; print('no'); sys.exit(3)"), no_tree, None,
                          Plain(tmpdir(self, "trn-rc-")))
        self.assertEqual((res["state"], res["exit"]), ("failed", 3))

    def test_an_unavailable_sandbox_runs_nothing(self):
        back = Plain(tmpdir(self, "trn-na-"))
        back.available = lambda: (False, "no sandbox here")
        marker = Path(back.root) / "ran"
        res = trn.execute(cmd("-c", f"open({str(marker)!r}, 'w')"), no_tree, None, back)
        self.assertEqual((res["state"], res["error"]), ("unavailable", "no sandbox here"))
        self.assertFalse(marker.exists())

    def test_processes_that_cannot_be_stopped_keep_their_scratch(self):
        back = Plain(tmpdir(self, "trn-left-"))
        back.reap = lambda ctx: [4242]
        with mock.patch.object(msb, "test_mark_unavailable") as marked:
            res = trn.execute(cmd("-c", "pass"), no_tree, None, back)
        self.assertEqual(res["state"], "error")
        self.assertIn("could not be stopped", res["error"])
        self.assertEqual(back.destroyed, [])            # D9: never delete under a live process
        marked.assert_called_once()


# ── F7: links out of the tree ────────────────────────────────────────────

class TheTree(unittest.TestCase):

    def setUp(self):
        self.base = Path(os.path.realpath(tmpdir(self, "trn-f7-")))
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("CANARY-f7\n")
        self.repo = self.base / "repo"
        self.repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        wt.git(["init", "-q"], cwd=self.repo)
        (self.repo / "ok.txt").write_text("fine\n")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "m.txt").write_text("m\n")
        os.symlink(str(self.outside / "secret.txt"), self.repo / "abs-link")
        os.symlink("../outside/secret.txt", self.repo / "rel-link")
        os.symlink(str(self.outside), self.repo / "dir-link")
        os.symlink("ok.txt", self.repo / "inside-link")
        wt.git(["add", "-A"], cwd=self.repo)
        wt.git(["commit", "-qm", "links"], cwd=self.repo, env_extra=env)
        self.tree = wt.git(["rev-parse", "HEAD^{tree}"], cwd=self.repo).text.strip()
        self.entry = {"common_dir": str(self.repo / ".git"), "id": "x", "path": str(self.repo)}

    def reaches_outside(self, dest):
        """Every path under dest that resolves to somewhere outside it."""
        out = []
        for root, dirs, files in os.walk(dest):
            for n in dirs + files:
                p = os.path.join(root, n)
                if not trn._inside(os.path.realpath(p), os.path.realpath(dest)):
                    out.append(os.path.relpath(p, dest))
        return sorted(out)

    def test_F7_the_export_leaves_out_every_link_that_leaves_the_tree(self):
        dest = self.base / "export"
        dest.mkdir()
        wt.export_tree(self.entry, self.tree, dest, GIB)
        self.assertEqual(self.reaches_outside(dest), [])
        self.assertEqual((dest / "ok.txt").read_text(), "fine\n")
        self.assertEqual((dest / "inside-link").read_text(), "fine\n")   # a link that stays is kept
        self.assertFalse((dest / ".git").exists())
        for name in ("abs-link", "rel-link", "dir-link"):
            self.assertFalse(os.path.lexists(dest / name), name)

    def test_F7_control_the_tree_really_carries_those_links(self):
        """The same archive unpacked with no filter does reach the canary:
        the export above is clean because of the filter, not the fixture."""
        import io
        import tarfile
        raw = wt.git(["archive", "--format=tar", self.tree], cwd=self.repo,
                     max_out=1 << 24).out
        dest = self.base / "raw"
        dest.mkdir()
        with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
            tf.extractall(dest, filter="fully_trusted")
        self.assertEqual(self.reaches_outside(dest), ["abs-link", "dir-link", "rel-link"])
        self.assertEqual((dest / "abs-link").read_text(), "CANARY-f7\n")

    def test_the_export_refuses_a_tree_over_its_cap(self):
        dest = self.base / "small"
        dest.mkdir()
        with self.assertRaises(wt.Refused) as cm:
            wt.export_tree(self.entry, self.tree, dest, 3)
        self.assertEqual(cm.exception.reason, "size")

    def test_a_tree_that_is_not_there_is_an_error_not_an_empty_run(self):
        dest = self.base / "none"
        dest.mkdir()
        with self.assertRaises(wt.GitError):
            wt.export_tree(self.entry, "0" * 40, dest, GIB)

    def test_F7_the_cleanup_unlinks_a_link_and_never_follows_it(self):
        scratch = self.base / "scratch"
        (scratch / "t" / "deep").mkdir(parents=True)
        (scratch / "t" / "f").write_text("x")
        os.symlink(str(self.outside), scratch / "t" / "to-dir")
        os.symlink(str(self.outside / "secret.txt"), scratch / "t" / "deep" / "to-file")
        locked = scratch / "t" / "locked"
        locked.mkdir()
        (locked / "inner").write_text("x")
        os.chmod(locked, 0)                              # a run can lock what it made
        self.assertEqual(trn.rmtree_nofollow(scratch), "")
        self.assertFalse(scratch.exists())
        self.assertEqual((self.outside / "secret.txt").read_text(), "CANARY-f7\n")
        self.assertEqual(sorted(os.listdir(self.outside)), ["secret.txt"])

    def test_F7_the_cleanup_refuses_a_path_that_is_itself_a_link(self):
        link = self.base / "run-dir"
        os.symlink(str(self.outside), link)
        self.assertIn("not a directory", trn.rmtree_nofollow(link))
        self.assertTrue((self.outside / "secret.txt").exists())
        self.assertTrue(os.path.islink(link))

    def test_F7_control_a_cleanup_that_follows_links_empties_the_target(self):
        """What the guard is for: the same walk with links followed deletes
        the file outside. (On a copy of it, so the canary itself stays.)"""
        target = self.base / "victim"
        target.mkdir()
        (target / "secret.txt").write_text("CANARY\n")
        scratch = self.base / "scratch2"
        scratch.mkdir()
        os.symlink(str(target), scratch / "to-dir")
        for root, _dirs, files in os.walk(scratch, followlinks=True):
            for f in files:
                os.unlink(os.path.join(root, f))
        self.assertEqual(os.listdir(target), [])

    def test_F7_a_subdir_that_links_out_of_the_tree_is_refused(self):
        tree = self.base / "tree"
        (tree / "pkg").mkdir(parents=True)
        os.symlink(str(self.outside), tree / "evil")
        self.assertEqual(trn.tree_cwd(tree, "pkg"), str(tree / "pkg"))
        self.assertEqual(trn.tree_cwd(tree, None), str(tree))
        self.assertEqual(trn.tree_cwd(tree, "gone"), str(tree))
        with self.assertRaises(trn.RunError):
            trn.tree_cwd(tree, "evil")
        with self.assertRaises(trn.RunError):
            trn.tree_cwd(tree, "../outside")

    def test_a_run_sees_the_exported_tree_and_its_scratch_goes_after(self):
        back = Plain(self.base / "runs")
        res = trn.execute(cmd("-c", "import os; print(sorted(os.listdir('.')))"),
                          lambda dest, cap: wt.export_tree(self.entry, self.tree, dest, cap),
                          "sub", back)
        self.assertEqual(res["state"], "passed", res["error"])
        self.assertIn(b"m.txt", res["log"])
        self.assertEqual(os.listdir(back.root), [])
        self.assertTrue((self.outside / "secret.txt").exists())


# ── the queue (D6) ───────────────────────────────────────────────────────

class TheQueue(unittest.TestCase):

    def setUp(self):
        self.runner = trn.Runner(Plain(tmpdir(self, "trn-q-")))
        self.seen = {}

    def job(self, jid, key, pane="p1", code="pass"):
        self.seen[jid] = []
        return {"id": jid, "key": key, "pane": pane, "cmd": cmd("-c", code), "subdir": None,
                "export": no_tree, "update": lambda **f: self.seen[jid].append(f)}

    def done(self, jid):
        return any(f.get("state") not in trn.ACTIVE for f in self.seen[jid])

    def test_a_job_reports_running_then_its_result(self):
        self.runner.submit(self.job("a" * 10, "k1", code="print('hi')"))
        self.assertTrue(wait_for(lambda: self.done("a" * 10), timeout=30))
        states = [f["state"] for f in self.seen["a" * 10]]
        self.assertEqual(states, ["running", "passed"])
        self.assertEqual(self.seen["a" * 10][-1]["log"], b"hi\n")
        self.assertFalse(self.runner.busy())

    def test_one_attempt_per_key_and_a_cap_per_pane(self):
        gate = Path(self.runner.backend.root) / "go"
        wait = f"import os, time\nwhile not os.path.exists({str(gate)!r}): time.sleep(0.05)\n"
        self.runner.submit(self.job("a" * 10, "k1", code=wait))
        with self.assertRaises(trn.Busy):
            self.runner.submit(self.job("b" * 10, "k1", pane="p2"))       # same key, any pane
        self.runner.submit(self.job("c" * 10, "k2"))                      # queued behind a
        with self.assertRaises(trn.Busy):
            self.runner.submit(self.job("d" * 10, "k3"))                  # the pane's cap
        self.runner.submit(self.job("e" * 10, "k3", pane="p2"))
        # One at a time: nothing behind the first has started.
        time.sleep(0.5)
        self.assertEqual(self.seen["c" * 10], [])
        gate.write_text("")
        for j in ("a", "c", "e"):
            self.assertTrue(wait_for(lambda j=j: self.done(j * 10), timeout=30), j)
        self.runner.submit(self.job("f" * 10, "k1"))                      # free again
        self.assertTrue(wait_for(lambda: self.done("f" * 10), timeout=30))


# ── review findings on #62: each with a control that shows it can fail ───

class ReviewFixes(unittest.TestCase):

    def test_a_nan_timeout_or_a_nul_in_a_toolchain_is_a_refusal_not_a_crash(self):
        for spec in ({"argv": [PY], "timeout": float("nan")},
                     {"argv": [PY], "toolchains": ["/opt/x\0y"]}):
            with self.assertRaises(trn.ConfigError, msg=repr(spec)):
                trn.validate(spec)
        self.assertEqual(trn.validate({"argv": [PY], "timeout": 5})["timeout"], 5)

    def _stuck(self, left):
        class Stuck(Plain):
            def confirm(self, ctx, proc):
                return False                       # the error path, not the normal one
            def reap(self, ctx):
                return list(left)
        return Stuck(tmpdir(self, "trn-stuck-"))

    def test_D9_holds_on_the_error_path_survivors_keep_their_scratch(self):
        with mock.patch.object(trn._msb, "test_mark_unavailable") as marked:
            b = self._stuck([424242])
            res = trn.execute(cmd("-c", "import time; time.sleep(30)"), no_tree, None, b)
            self.assertEqual(res["state"], "unavailable")
            self.assertEqual(b.destroyed, [])
            self.assertIn("left in place", res["error"] or "")
            self.assertTrue(marked.called)
            # Control: with nothing left, the same path does clean up.
            b = self._stuck([])
            trn.execute(cmd("-c", "import time; time.sleep(30)"), no_tree, None, b)
            self.assertEqual(len(b.destroyed), 1)

    def test_D9_the_janitor_leaves_a_run_with_survivors_alone(self):
        state, root = Path(tmpdir(self, "trn-jst-")), os.path.realpath(tmpdir(self, "trn-jrt-"))
        run = state / "test-runs" / "abcdef0123"
        run.mkdir(parents=True)
        (run / "mount").write_text(os.path.join(root, "abcdef"))
        for left, destroyed in (([7], False), ([], True)):      # the second is the control
            with mock.patch.object(trn, "state_dir", return_value=state), \
                    mock.patch.object(trn._msb, "test_scratch_root", return_value=root), \
                    mock.patch.object(trn._msb, "test_sweep", return_value=([], left)), \
                    mock.patch.object(trn._msb, "test_mark_unavailable"), \
                    mock.patch.object(trn._msb, "test_scratch_destroy",
                                      return_value="busy") as destroy:
                trn.Sandbox().janitor()
            self.assertEqual(destroy.called, destroyed, left)

    def test_the_key_stays_taken_until_the_result_is_recorded(self):
        runner = trn.Runner(Plain(tmpdir(self, "trn-q2-")))
        recording, release = threading.Event(), threading.Event()

        def update(**f):
            if f.get("state") not in trn.ACTIVE:
                recording.set()
                release.wait(30)
        job = {"id": "a" * 10, "key": "k", "pane": "p", "cmd": cmd("-c", "pass"),
               "subdir": None, "export": no_tree, "update": update}
        runner.submit(job)
        self.assertTrue(recording.wait(30))
        with self.assertRaises(trn.Busy):
            runner.submit(dict(job, id="b" * 10))
        release.set()
        self.assertTrue(wait_for(lambda: not runner.busy(), timeout=30))
        runner.submit(dict(job, id="c" * 10, update=lambda **f: None))   # control: free

    def test_the_reader_works_on_a_pipe_fd_past_FD_SETSIZE(self):
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < 2100:
            want = 2100 if hard == resource.RLIM_INFINITY else min(2100, hard)
            if want < 2100:
                self.skipTest("cannot raise the fd limit")
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        r, w = os.pipe()
        hi = os.dup2(r, 2000)
        os.close(r)
        self.addCleanup(os.close, hi)
        os.write(w, b"x" * 10)
        os.close(w)
        sink = trn.HeadTail()
        trn.drain(hi, sink, grace=2)
        self.assertEqual(sink.total, 10)
        with self.assertRaises(ValueError):             # control: what select did here
            import select
            select.select([hi], [], [], 0)

    def test_hub_start_skips_the_self_check_when_no_repo_is_configured(self):
        import hub
        for configured, checked in ((False, False), (True, True)):   # True: the control
            with mock.patch.object(hub.features, "is_on", return_value=True), \
                    mock.patch.object(hub, "MGR") as mgr, \
                    mock.patch.object(trn, "any_configured", return_value=configured), \
                    mock.patch.object(msb, "test_available",
                                      return_value=(True, "")) as avail:
                hub.test_sandbox_check()
            self.assertEqual(avail.called, checked, configured)
            if sys.platform == "darwin":                 # the janitor starts either way
                self.assertTrue(mgr.test_runner.return_value.start.called)

    def test_a_result_replaces_the_record_and_never_mutates_it(self):
        import sessions
        recs = [{"id": "a" * 10, "state": "running"}]
        old = recs[0]
        saved = []

        class P:
            tests = recs
            def save_meta(self):
                saved.append([dict(t) for t in self.tests])
            def emit(self, *a, **k):
                pass
        p = P()
        m = sessions.Manager.__new__(sessions.Manager)
        m._test_done(p, "a" * 10, {"state": "passed", "exit": 0})
        self.assertEqual(old["state"], "running")          # the old record is untouched
        self.assertEqual(p.tests[0]["state"], "passed")
        self.assertIn("ended", p.tests[0])
        self.assertEqual(saved[-1][0]["state"], "passed")


# ── the Manager: the badge on a real own-branch pane ─────────────────────

class BadgeCase(LifecycleCase):

    REAL = False        # True: the real sandbox backend and its real self-check

    def setUp(self):
        super().setUp()
        self.cfg = Path(os.environ["CORRAL_LIGHT_CONFIG_DIR"]) / "test-commands.json"
        self.addCleanup(lambda: self.cfg.unlink(missing_ok=True))
        if self.REAL:
            return
        self.mgr._test_runner = trn.Runner(Plain(tmpdir(self, "trn-mgr-")))
        ok = mock.patch.object(msb, "test_available",
                               lambda refresh=False, cached_only=False: (True, ""))
        ok.start()
        self.addCleanup(ok.stop)

    def configure(self, *argv, **over):
        repo = os.path.realpath(str(self.repo))
        self.cfg.write_text(json.dumps({"repos": {repo: dict({"argv": list(argv)}, **over)}}))
        os.utime(self.cfg, ns=(time.time_ns(), time.time_ns()))

    def author(self):
        p = self.pane()
        self.say(p, "write a.txt changed by the author")
        self.assertTrue(wait_for(lambda: (p.worktree_summary or {}).get("files")))
        return p

    def settled(self, p, tid, timeout=30):
        def done():
            t = next((t for t in p.tests if t["id"] == tid), None)
            return t if t and t["state"] not in trn.ACTIVE else None
        self.assertTrue(wait_for(done, timeout=timeout), p.tests)
        return done()


class TheBadge(BadgeCase):

    def test_unconfigured_is_refused_and_shown_as_unconfigured(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        with self.assertRaises(wt.Refused) as cm:
            self.mgr.worktree_test(p.id, snap["tree"])
        self.assertEqual(cm.exception.reason, "unconfigured")
        view = p.worktree_view()["tests"]
        self.assertEqual((view["configured"], view["attempts"]), (False, []))

    def test_F3_a_relative_command_never_reaches_the_runner(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure("./run")
        with self.assertRaises(wt.Refused) as cm:
            self.mgr.worktree_test(p.id, snap["tree"])
        self.assertEqual(cm.exception.reason, "config")
        self.assertEqual(list(p.tests), [])
        self.assertFalse(self.mgr.test_runner().busy())
        view = p.worktree_view()["tests"]
        self.assertFalse(view["configured"])
        self.assertIn("absolute", view["configError"])

    def test_the_run_is_of_the_frozen_tree_the_card_shows(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure(PY, "-c", "print(open('a.txt').read())")
        with self.assertRaises(wt.Refused) as cm:
            self.mgr.worktree_test(p.id, "0" * 40)      # not the snapshot: refused
        self.assertEqual(cm.exception.reason, "changed")
        # The live file moves on after the freeze; the run still reads the frozen one.
        (Path(self.entry(p)["path"]) / "a.txt").write_text("edited after the snapshot\n")
        rec = self.mgr.worktree_test(p.id, snap["tree"])
        done = self.settled(p, rec["id"])
        self.assertEqual(done["state"], "passed", done)
        log = self.mgr.worktree_test_log(p.id, rec["id"])
        self.assertIn("changed by the author", log)
        self.assertNotIn("edited after the snapshot", log)
        self.assertEqual((done["tree"], done["n"]), (snap["tree"], 1))
        # The log lives in hub state, never in the tree (D7).
        self.assertTrue((p.dir / "tests" / f"{rec['id']}.log").exists())
        self.assertNotIn(".test.log", os.listdir(self.entry(p)["path"]))

    def test_the_badge_never_blocks_commit(self):
        """Decision §6: information only. A failed run, and one still
        running, leave Commit exactly as it was."""
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure(PY, "-c", "import sys; sys.exit(1)")
        rec = self.mgr.worktree_test(p.id, snap["tree"])
        self.assertEqual(self.settled(p, rec["id"])["state"], "failed")
        self.configure(PY, "-c", "import time; time.sleep(30)")
        running = self.mgr.worktree_test(p.id, snap["tree"])
        self.assertIn(next(t for t in p.tests if t["id"] == running["id"])["state"], trn.ACTIVE)
        c = self.mgr.worktree_commit(p.id, snap["tree"], snap["head"], snap["index_id"], "m")
        self.assertTrue(c.get("oid") or c.get("commit") or c, c)
        self.assertEqual(wt.git(["log", "-1", "--format=%s"], cwd=self.entry(p)["path"]).text.strip(), "m")

    def test_no_branch_action_reads_a_test_result(self):
        """Structural half of the same rule: commit, publish, mark-reviewed
        and discard do not mention the runner or its records."""
        for name in ("worktree_commit", "worktree_publish", "worktree_mark_reviewed",
                     "worktree_discard", "_worktree_action"):
            src = inspect.getsource(getattr(self.sessions.Manager, name))
            for word in (".tests", "_trn", "test_runner", "worktree_test"):
                self.assertNotIn(word, src, f"{name} reads {word}")

    def test_D8_a_retry_keeps_the_earlier_failure_and_a_new_command_makes_it_stale(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        flag = Path(tmpdir(self, "trn-flag-")) / "second"
        self.configure(PY, "-c", f"import os, sys; p = {str(flag)!r}\n"
                                 "if os.path.exists(p): sys.exit(0)\n"
                                 "open(p, 'w'); sys.exit(1)")
        first = self.settled(p, self.mgr.worktree_test(p.id, snap["tree"])["id"])
        second = self.settled(p, self.mgr.worktree_test(p.id, snap["tree"])["id"])
        self.assertEqual((first["state"], second["state"], second["n"]), ("failed", "passed", 2))
        view = p.worktree_view()["tests"]
        self.assertEqual([a["state"] for a in view["attempts"]], ["passed", "failed"])
        self.assertEqual([a["stale"] for a in view["attempts"]], [False, False])
        self.configure(PY, "-c", "pass")                 # the command changed
        self.assertEqual([a["stale"] for a in p.worktree_view()["tests"]["attempts"]],
                         [True, True])

    def test_D9_a_restart_turns_a_running_attempt_into_an_error(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure(PY, "-c", "import time; time.sleep(30)")
        rec = self.mgr.worktree_test(p.id, snap["tree"])
        self.assertTrue(wait_for(lambda: p.tests[0]["state"] == "running", timeout=20))
        meta = json.loads((p.dir / "meta.json").read_text())
        q = self.sessions.Pane.from_meta(meta, self.mgr)
        self.assertEqual((q.tests[0]["id"], q.tests[0]["state"]), (rec["id"], "error"))
        self.assertIn("restarted", q.tests[0]["error"])

    def test_a_known_unavailable_sandbox_is_refused_with_its_reason(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure(PY, "-c", "pass")
        with mock.patch.object(msb, "test_available",
                               lambda refresh=False, cached_only=False: (False, "no Seatbelt")):
            with self.assertRaises(wt.Refused) as cm:
                self.mgr.worktree_test(p.id, snap["tree"])
            self.assertEqual((cm.exception.reason, cm.exception.detail),
                             ("unavailable", "no Seatbelt"))
            view = p.worktree_view()["tests"]
            self.assertEqual((view["available"], view["why"]), (False, "no Seatbelt"))
        self.assertEqual(list(p.tests), [])

    def test_the_log_route_serves_only_this_panes_runs(self):
        p = self.author()
        for bad in ("../../meta", "zzzzzzzzzz", "", "0" * 10):
            with self.assertRaises(ValueError, msg=bad):
                self.mgr.worktree_test_log(p.id, bad)


class TheRoutes(BadgeCase):
    """Over a real socket: the pairing cookie, the refusals, the switch."""

    def setUp(self):
        super().setUp()
        import auth
        import hub
        from http.server import ThreadingHTTPServer
        self._old_mgr, hub.MGR = hub.MGR, self.mgr
        self.addCleanup(setattr, hub, "MGR", self._old_mgr)
        self.cookie = f"{hub.COOKIE}={auth.mint()}"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, method, path, body=None, cookie=True):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=60)
        raw = json.dumps(body).encode() if body is not None else None
        headers = {"Cookie": self.cookie} if cookie else {}
        if raw is not None:
            headers.update({"Content-Type": "application/json", "Content-Length": str(len(raw))})
        c.request(method, path, body=raw, headers=headers)
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def test_run_and_log_over_the_wire(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        body = {"pane": p.id, "tree": snap["tree"]}
        st, _ = self.call("POST", "/api/session/worktree/test", body, cookie=False)
        self.assertIn(st, (401, 403))
        st, out = self.call("POST", "/api/session/worktree/test", body)
        self.assertEqual((st, out.get("reason")), (409, "unconfigured"))
        self.configure("./run")
        st, out = self.call("POST", "/api/session/worktree/test", body)
        self.assertEqual((st, out.get("reason")), (409, "config"))          # F3, at the route
        self.configure(PY, "-c", "print('<b>over the wire</b>')")
        st, out = self.call("POST", "/api/session/worktree/test", dict(body, tree="nope"))
        self.assertEqual(st, 400, out)
        st, out = self.call("POST", "/api/session/worktree/test", body)
        self.assertEqual(st, 200, out)
        tid = out["test"]["id"]
        self.assertEqual(self.settled(p, tid)["state"], "passed")
        st, out = self.call("GET", f"/api/session/worktree/testlog?pane={p.id}&id={tid}")
        self.assertEqual((st, out.get("log")), (200, "<b>over the wire</b>\n"))
        st, _ = self.call("GET", f"/api/session/worktree/testlog?pane={p.id}&id={tid}",
                          cookie=False)
        self.assertIn(st, (401, 403))
        st, _ = self.call("GET", f"/api/session/worktree/testlog?pane={p.id}&id=0000000000")
        self.assertEqual(st, 404)

    def test_switched_off_the_routes_are_refused(self):
        import features
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        self.configure(PY, "-c", "pass")
        off = Path(os.environ["CORRAL_LIGHT_CONFIG_DIR"]) / "features-off.json"
        off.write_text(json.dumps({"off": {"tests": "not on this hub"}}))
        self.addCleanup(lambda: off.unlink(missing_ok=True))
        self.assertEqual(features.gated("/api/session/worktree/test"), "tests")
        self.assertEqual(features.gated("/api/session/worktree/testlog"), "tests")
        self.assertIsNone(features.gated("/api/session/worktree/commit"))   # the branch still works
        st, _out = self.call("POST", "/api/session/worktree/test",
                             {"pane": p.id, "tree": snap["tree"]})
        self.assertEqual(st, 404)
        self.assertEqual(list(p.tests), [])


class NoSandboxNoRun(unittest.TestCase):

    @unittest.skipIf(sys.platform == "darwin" and platform.machine() == "arm64",
                     "this host may have the test sandbox")
    def test_hosts_without_the_proven_sandbox_say_so_and_run_nothing(self):
        ok, why = msb.test_available()
        self.assertFalse(ok)
        self.assertIn("Apple silicon", why)
        res = trn.execute(cmd("-c", "print('ran')"), no_tree, None, trn.Sandbox())
        self.assertEqual(res["state"], "unavailable")
        self.assertNotIn(b"ran", res["log"])


# ── the real sandbox, where there is one ─────────────────────────────────

MAC = sys.platform == "darwin" and platform.machine() == "arm64"


@unittest.skipUnless(MAC, "the test sandbox is macOS on Apple silicon only")
class TheSandbox(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.ok, cls.why = msb.test_available(refresh=True)

    def setUp(self):
        self.assertTrue(self.ok, f"the test sandbox must work on this Mac: {self.why}")
        self.base = Path(os.path.realpath(tmpdir(self, "trn-sbx-")))

    def test_F1_control_without_the_sweep_children_outlive_the_run(self):
        ok, why = msb._test_selfcheck(_sweep=lambda allow, deny: (set(), []))
        self.assertFalse(ok)
        self.assertIn("F1:", why)

    def test_F1b_control_without_the_profile_every_probe_escapes(self):
        def bare(argv, **kw):
            return ["/usr/bin/env", "-i", f"HOME={kw['home']}", f"PATH={msb.TEST_PATH}", *argv]
        ok, why = msb._test_selfcheck(_build=bare)
        self.assertFalse(ok)
        for seen in ("launchd or tmux started a process", "reached a loopback listener",
                     "submit succeeded", "does not see the run's sandbox"):
            self.assertIn(seen, why)

    def test_a_sandbox_check_that_stops_answering_makes_the_sandbox_unavailable(self):
        """sandbox_check is undocumented. If a macOS update breaks it the
        reaper is blind, so the startup check must say no, and say why."""
        self.addCleanup(msb.test_available, True)        # put the real answer back
        with mock.patch.object(msb, "_sandbox_check", return_value=-1):
            ok, why = msb.test_available(refresh=True)
        self.assertFalse(ok)
        self.assertIn("sandbox_check does not see the run's sandbox", why)
        self.assertIn("F1:", why)                        # and its children were not reaped
        self.assertEqual(msb.test_available(cached_only=True), (ok, why))
        with mock.patch.object(msb, "_sandbox_check", side_effect=AttributeError("gone")):
            ok, why = msb.test_available(refresh=True)
        self.assertFalse(ok)
        self.assertIn("did not run", why)
        # And a run is refused while it is so.
        res = trn.execute(cmd("-c", "print('ran')"), no_tree, None, trn.Sandbox())
        self.assertEqual(res["state"], "unavailable")
        self.assertNotIn(b"ran", res["log"])

    def test_the_port_denies_hold_on_every_port_not_some(self):
        """Measured 2026-12-10: with the denies before the last network
        allow, the same rule held for some port numbers and not others."""
        root = msb.ensure_test_scratch_root()
        scratch = Path(root) / f"t-{os.getpid()}"
        scratch.mkdir()
        self.addCleanup(shutil.rmtree, scratch, True)
        allow, deny = self.base / "allow", self.base / "deny"
        allow.touch(), deny.touch()
        socks = []
        for _ in range(24):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            socks.append(s)
            self.addCleanup(s.close)
        ports = [s.getsockname()[1] for s in socks]
        listed = msb.outside_listeners()
        self.assertTrue(set(ports) <= set(listed))
        profile = dict(scratch=str(scratch), home=str(scratch), tmp=str(scratch),
                       allow=str(allow), deny=str(deny))
        self.assertEqual(msb.test_preflight(ports=listed, **profile), [])
        # Control: leave one listener out of the denies and it is reached.
        self.assertEqual(msb.test_preflight(ports=ports[:1], **profile), [])
        argv = msb.build_test_argv([PY, "-I", "-c", msb._PREFLIGHT, str(ports[1])],
                                   denied_ports=ports[:1], **profile)
        out = subprocess.run(argv, capture_output=True, text=True, cwd=scratch).stdout
        self.assertEqual(out.split(), [str(ports[1])])

    def test_one_run_end_to_end_in_the_real_sandbox(self):
        canary = Path.home() / f".corral-trn-canary-{os.getpid()}"
        canary.write_text("CANARY-home\n")
        self.addCleanup(canary.unlink)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        code = f'''
import os, socket, subprocess, sys, time
print("cwd", sorted(os.listdir(".")))
print("home-in-scratch", os.environ["HOME"].startswith("/private/tmp/"))
try: print("LEAK", open({str(canary)!r}).read())
except OSError: print("canary refused")
s = socket.socket(); s.settimeout(2)
try: s.connect(("127.0.0.1", {listener.getsockname()[1]})); print("LEAK reached the listener")
except OSError: print("listener refused")
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
c = socket.socket(); c.connect(srv.getsockname()); print("own loopback server ok")
u = socket.socket(socket.AF_UNIX); u.bind(os.path.join(os.environ["TMPDIR"], "u.sock")); print("unix ok")
open("written.txt", "w").write("x")
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
open(os.path.join(os.environ["TMPDIR"], "kid"), "w").write(str(kid.pid)); print("kid", kid.pid)
'''
        runs = trn.state_dir() / "test-runs"
        seen = {}

        def export(dest, cap):
            (Path(dest) / "ok.txt").write_text("fine\n")
            seen["mount"] = os.path.dirname(dest)
        res = trn.execute(cmd("-c", code, timeout=60, scratch_mb=64), export, None, trn.Sandbox())
        log = res["log"].decode()
        self.assertEqual(res["state"], "passed", (res["error"], log))
        for line in ("cwd ['ok.txt']", "home-in-scratch True", "canary refused",
                     "listener refused", "own loopback server ok", "unix ok"):
            self.assertIn(line, log)
        self.assertNotIn("LEAK", log)
        self.assertNotIn("CANARY", log)
        # The child that left the process group is dead, and scratch is gone.
        kid = int(log.split("kid ")[1].split()[0])
        self.assertTrue(wait_for(lambda: not msb._alive(kid), timeout=5), "the child outlived the run")
        self.assertFalse(os.path.exists(seen["mount"]))
        self.assertEqual(os.listdir(runs) if runs.exists() else [], [])

    def test_F8_a_full_scratch_is_the_runs_problem_only(self):
        fill = ("import os\nn = 0\ntry:\n"
                "    while n < 400:\n"
                "        open(f'f{n}', 'wb').write(b'\\0' * (1 << 20)); n += 1\n"
                "except OSError as e:\n    print('stopped', e.errno)\nprint('wrote', n)\n")
        res = trn.execute(cmd("-c", fill, timeout=120, scratch_mb=64), no_tree, None,
                          trn.Sandbox())
        log = res["log"].decode()
        self.assertIn("stopped 28", log, (res, log))    # ENOSPC inside the image
        wrote = int(log.split("wrote ")[1].split()[0])
        self.assertLess(wrote, 64)
        # A full scratch still detaches and deletes.
        self.assertIsNone(res["error"])
        runs = trn.state_dir() / "test-runs"
        self.assertEqual(os.listdir(runs) if runs.exists() else [], [])

    def test_a_timeout_in_the_real_sandbox_reaps_and_cleans_up(self):
        res = trn.execute(cmd("-u", "-c", "import time; print('up'); time.sleep(600)",
                              timeout=2, scratch_mb=64), no_tree, None, trn.Sandbox())
        self.assertEqual(res["state"], "timed_out", res)
        self.assertIn(b"up", res["log"])
        runs = trn.state_dir() / "test-runs"
        self.assertEqual(os.listdir(runs) if runs.exists() else [], [])


@unittest.skipUnless(MAC, "the test sandbox is macOS on Apple silicon only")
class TheWholePath(BadgeCase):
    """Run tests on a real own-branch pane, in the real sandbox: snapshot,
    git archive into a scratch image, the profile, the reaper, the badge."""

    REAL = True

    def setUp(self):
        import tarfile
        if not hasattr(tarfile, "data_filter"):
            self.skipTest("this Python's tarfile has no data_filter (needs 3.9.17 or later)")
        super().setUp()
        ok, why = msb.test_available()
        self.assertTrue(ok, why)

    def test_the_card_gets_a_real_result_for_its_frozen_tree(self):
        p = self.author()
        snap = self.mgr.worktree_snapshot(p.id)
        home_file = Path.home() / f".corral-trn-whole-{os.getpid()}"
        home_file.write_text("CANARY-whole\n")
        self.addCleanup(home_file.unlink)
        self.configure(PY, "-c",
                       "import os, sys\n"
                       "print('tree', open('a.txt').read().strip())\n"
                       "print('git dir', os.path.exists('.git'))\n"
                       f"try: print('LEAK', open({str(home_file)!r}).read())\n"
                       "except OSError: print('home refused')\n"
                       "sys.exit(7)", scratch_mb=64)
        rec = self.mgr.worktree_test(p.id, snap["tree"])
        done = self.settled(p, rec["id"], timeout=90)
        log = self.mgr.worktree_test_log(p.id, rec["id"])
        self.assertEqual((done["state"], done["exit"]), ("failed", 7), (done, log))
        self.assertIn("changed by the author", log)
        self.assertIn("git dir False", log)
        self.assertIn("home refused", log)
        self.assertNotIn("CANARY", log)
        view = p.worktree_view()["tests"]
        self.assertEqual((view["available"], view["attempts"][0]["stale"]), (True, False))
        runs = trn.state_dir() / "test-runs"
        self.assertEqual(os.listdir(runs) if runs.exists() else [], [])


if __name__ == "__main__":
    unittest.main()
