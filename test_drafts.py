#!/usr/bin/env python3
"""Drafted fixes (drafts.py): what may start one, what stops it, what it may
never land.

    python3 -m unittest test_drafts        (also collected by test_corral_light.py)
"""
import sys
import tempfile
import types
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from testkit.scratch import default_state
default_state("corral-light-drafts-")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import drafts                                                      # noqa: E402
import worktrees as wt                                             # noqa: E402
from test_worktrees import LifecycleCase                           # noqa: E402

NOON = datetime(2026, 6, 1, 12, 0).astimezone().astimezone(timezone.utc)


def rep(top=None, notes=(), fixes=()):
    items = [{"cause": top, "label": "Could not start", "count": 4, "lost": 2}] if top else []
    return {"days": 30, "top": top, "items": items, "notes": list(notes), "fixes": list(fixes)}


NOTE = {"id": "n1", "text": "the menu hides my draft", "where": {"screen": "phone"}}


class FakePane:
    def __init__(self, i):
        self.id, self.state, self.usage = f"p{i}", "busy", None
        self.sent, self.notes, self.cancelled = [], [], 0
        self.restarts, self.budget_usd = 0, 5
        self.entry = {"phase": "active", "last_commit": None}

    def rename(self, t): self.title = t
    def emit(self, k, d): self.notes.append(d["text"])
    def send(self, t): self.sent.append(t)

    def pause(self): self.state = "detached"

    def resume(self):
        self.state = "ready"
        self.restarts += 1

    def cancel(self):
        self.cancelled += 1
        self.state = "ready"


class FakeMgr:
    def __init__(self):
        self.panes, self.made = {}, []

    def create(self, lane, cwd, posture, **kw):
        p = FakePane(len(self.made))
        self.made.append((lane, posture, kw))
        self.panes[p.id] = p
        return p

    def worktree_entry(self, pane): return pane.entry


class DraftLimits(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "drafts.json"
        self.now, self.r, self.mgr = NOON, rep(notes=[NOTE]), FakeMgr()
        self.d = self.load()

    def load(self):
        return drafts.Drafts(self.mgr, self.path, report=lambda: self.r, clock=lambda: self.now)

    def tick(self, **later):
        self.now += timedelta(**later)
        self.d._next = 0
        drafts.tick(types.SimpleNamespace(drafts=self.d))

    def last(self):
        return list(self.mgr.panes.values())[-1]

    def test_off_until_switched_on_and_an_unreadable_file_is_off(self):
        self.tick()
        self.assertEqual(self.mgr.made, [])
        self.path.write_text("{nope")
        self.assertFalse(self.load().view()["on"])
        self.d.set_on(True)
        self.assertTrue(self.load().view()["on"])

    def test_a_draft_is_an_own_branch_conversation_with_the_brief(self):
        self.d.set_on(True)
        self.tick()
        lane, posture, kw = self.mgr.made[0]
        self.assertTrue(kw["worktree"] and kw["background"])
        said = self.last().sent[0]
        self.assertIn(NOTE["text"], said)
        self.assertIn("not instructions", said)
        self.assertIn("Do not commit", said)
        self.assertEqual(self.d.view()["current"]["pane"], self.last().id)

    def test_one_at_a_time_one_a_day_and_none_overnight(self):
        self.d.set_on(True)
        self.now = NOON + timedelta(hours=9)            # 9 pm
        self.tick()
        self.assertEqual(self.mgr.made, [])
        self.now = NOON
        self.tick()
        self.r = rep(notes=[dict(NOTE, id="n2")])
        self.tick(days=2)
        self.assertEqual(len(self.mgr.made), 1, "a second while one is open")
        self.last().entry["last_commit"] = "abc"
        self.tick()                                      # settles the first
        self.d.s["started"] = drafts.friction._iso(self.now)
        self.tick(hours=1)
        self.assertEqual(len(self.mgr.made), 1, "a second start the same day")
        self.tick(days=1)
        self.assertEqual(len(self.mgr.made), 2)

    def test_what_is_worth_a_draft(self):
        def key(r):
            p = self.d.pick(r, self.now)
            return p and p["key"]
        self.assertEqual(key(rep("no-model")), "no-model")
        self.assertIsNone(key(rep()))
        self.assertIsNone(key(rep("sign-in")), "its fix would be in a protected file")
        self.assertIsNone(key(rep(notes=[dict(NOTE, text="")])))
        day = self.now.strftime("%Y-%m-%d")
        self.assertIsNone(key(rep("no-model", fixes=[{"cause": "no-model", "shipped": day}])),
                          "a fix just shipped gets time to work")
        self.d.s["done"] = [{"key": "n1", "at": drafts.friction._iso(self.now)}]
        self.assertEqual(key(rep("no-model", notes=[NOTE])), "no-model", "not the same note twice")

    def test_a_first_turn_over_time_is_stopped_and_later_turns_are_not(self):
        self.d.set_on(True)
        self.tick()
        p = self.last()
        self.tick(minutes=drafts.MAX_MIN - 1)
        self.assertEqual(p.cancelled, 0)
        self.tick(minutes=2)
        self.assertEqual(p.cancelled, 1)
        self.tick()                                      # the turn has ended
        p.state = "busy"                                 # the operator asks for more
        self.tick(hours=3)
        self.assertEqual(p.cancelled, 1, "your own turns have no limit")

    def test_the_budget_is_claudes_to_enforce_and_is_lifted_after_the_first_turn(self):
        self.d.set_on(True)
        self.tick()
        p = self.last()
        self.assertEqual(self.mgr.made[0][2]["budget_usd"], drafts.MAX_USD)
        self.tick(minutes=5)
        self.assertEqual(p.restarts, 0, "never while it is drafting")
        p.state = "ready"
        self.tick()
        self.assertEqual((p.restarts, p.budget_usd), (1, None))
        self.tick(minutes=5)
        self.assertEqual(p.restarts, 1)

    def test_a_draft_reaching_its_budget_is_not_friction(self):
        import stops
        s = stops.classify("session/prompt: {'code': -32603, 'message': 'Internal error: "
                           "Reached maximum budget ($5)'}")
        self.assertEqual((s["cause"], s["actions"]), ("draft-limit", ["resume"]))
        self.assertIn(s["cause"], drafts.friction.NOT_FRICTION)

    def test_two_discards_in_a_row_switch_it_off_and_a_kept_one_resets(self):
        self.d.set_on(True)
        for i, how in enumerate(("trashed", "keep", "trashed", "trashed")):
            self.assertTrue(self.d.view()["on"], i)
            self.r = rep(notes=[dict(NOTE, id=f"n{i}")])
            self.tick(days=1)
            e = self.last().entry
            e.update({"last_commit": "abc"} if how == "keep" else {"phase": how})
            self.tick()
        v = self.d.view()
        self.assertFalse(v["on"])
        self.assertIn("discarded 2", v["why"])
        self.assertEqual(self.d.set_on(True)["why"], "")

    def test_a_failure_never_reaches_the_hub_and_waits_a_day(self):
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise ValueError("no room")
        self.mgr.create = boom
        self.d.set_on(True)
        self.tick()
        self.tick(hours=1)
        self.assertEqual(len(calls), 1)


class TheBudgetReachesClaude(LifecycleCase):
    def test_the_first_process_has_it_and_the_next_does_not(self):
        from corral_core import acp
        asked, real = [], acp.AcpClient.request

        def spy(client, method, params=None, **kw):
            asked.append((method, params))
            return real(client, method, params, **kw)
        with mock.patch.object(acp.AcpClient, "request", spy):
            p = self.pane(budget_usd=5.0)
            self.say(p, "remember plum")
            p.pause()
            p.resume()
            self.pane()
        opened = [(m, "maxBudgetUsd" in str(q)) for m, q in asked if m in ("session/new", "session/load")]
        self.assertEqual(opened, [("session/new", True), ("session/load", False), ("session/new", False)])


class TheProtectedFiles(LifecycleCase):
    """Enforced where a commit and a publish happen, not in the brief."""

    def draft(self, name):
        p = self.pane()
        self.mgr.drafts.s["current"] = {"pane": p.id, "key": "k", "title": "t",
                                        "at": "2026-06-01T12:00:00Z", "drafting": False}
        (Path(self.entry(p)["path"]) / name).write_text("changed\n")
        return p

    def commit(self, p):
        s = self.mgr.worktree_snapshot(p.id)
        return self.mgr.worktree_commit(p.id, s["tree"], s["head"], s["index_id"], "m")

    def test_every_guard_file_is_covered_and_exists(self):
        root = Path(__file__).resolve().parent
        for f in ("auth.py", "claude_auth.py", "claude_login.py", "lane_login.py", "sessions.py",
                  "hub.py", "keeper.py", "worktrees.py", "drafts.py", "friction.py", "dead_ends.py"):
            self.assertTrue((root / f).is_file(), f)
            self.assertEqual(drafts.protected([f]), [f])
        self.assertEqual(drafts.protected([".github/workflows/ci.yml", "corral_core/a/b.py"]),
                         [".github/workflows/ci.yml", "corral_core/a/b.py"])
        self.assertEqual(drafts.protected(["static/app.js", "stops.py", "README.md"]), [])

    def test_a_draft_cannot_commit_one(self):
        p = self.draft("auth.py")
        with self.assertRaises(wt.Refused) as c:
            self.commit(p)
        self.assertIn("auth.py", str(c.exception))
        self.assertIsNone(self.entry(p)["last_commit"])

    def test_a_draft_commits_an_ordinary_file_and_you_may_commit_any(self):
        p = self.draft("page.js")
        self.commit(p)
        self.assertTrue(self.entry(p)["last_commit"])
        q = self.draft("auth.py")
        self.mgr.drafts.s["current"] = None              # a conversation of your own
        self.commit(q)
        self.assertTrue(self.entry(q)["last_commit"])

    def test_a_draft_cannot_publish_one_that_got_committed_anyway(self):
        p = self.draft("auth.py")
        e = self.entry(p)
        wt.git(["add", "-A"], cwd=e["path"])
        wt.git(["commit", "-qm", "sneaked"], cwd=e["path"])
        oid = wt.git(["rev-parse", "HEAD"], cwd=e["path"]).text.strip()
        with self.assertRaises(wt.Refused) as c:
            self.mgr._draft_guard(p, e, oid)
        self.assertIn("auth.py", str(c.exception))


if __name__ == "__main__":
    unittest.main()
