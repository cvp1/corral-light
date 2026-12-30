#!/usr/bin/env python3
"""What gets in the way: the stop table, the count, the notes, the verdicts.

    python3 test_friction.py
"""
import json
import os
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state("light-friction-")
import friction                                                   # noqa: E402
import stops                                                      # noqa: E402

NOW = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)          # 11:00 in Phoenix


def iso(days_ago=0, minutes=0):
    return (NOW - timedelta(days=days_ago) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


# Real wordings, seen on the wall between August and December 2026.
SEEN = {
    "session/new: {'code': -32000, 'message': 'Authentication required'}": "sign-in",
    "session/prompt: {'code': -32603, 'message': \"Internal error: You've hit your 5-hour limit · "
    "resets 2:40pm (America/Phoenix)\", 'data': {'errorKind': 'rate_limit'}}": "usage-limit",
    "session/prompt: {'code': -32603, 'data': {'message': 'You’ve hit your usage limit. Upgrade to "
    "Pro or try again at 5:26 PM.', 'codexErrorInfo': 'usageLimitExceeded'}}": "usage-limit",
    "session/new: {'data': {'details': 'Codex did not return any models'}}": "no-model",
    "Antigravity (Gemini) offers no model matching the lane intent (x)": "no-model",
    "Internal error: Claude Code skipped the invalid settings file /x/settings.json": "settings",
    "agent exited rc=127: codex-acp adapter not installed": "not-installed",
    "could not resume: session/load: {'message': 'Resource not found: 1-2'}": "conversation-gone",
    "Internal error: API Error: 529 Overloaded.": "outage",
    "agent exited rc=1": "unexplained",
    "session/prompt: closed by you": "closed",
}


class TheTable(unittest.TestCase):
    def test_every_wording_seen_gets_its_cause(self):
        for text, cause in SEEN.items():
            self.assertEqual(stops.classify(text, NOW)["cause"], cause, text)

    def test_every_cause_has_words_and_a_next_step(self):
        for text, cause in SEEN.items():
            c = stops.classify(text, NOW)
            self.assertLessEqual(set(c["actions"]), set(stops.ACTIONS))
            if cause != "closed":
                self.assertTrue(c["say"] and c["actions"], cause)

    def test_reset_times(self):
        for text, want in (
                ("resets 2:40pm (America/Phoenix)", "2026-12-29T21:42:00Z"),
                ("resets 1am (America/Phoenix)", "2026-12-30T08:02:00Z"),    # already past: tomorrow
                ("resets 12am (UTC)", "2026-12-30T00:02:00Z"),
                ("resets 12pm (America/Phoenix)", "2026-12-29T19:02:00Z")):
            at = stops.reset_at("You've hit your session limit · " + text, NOW)
            self.assertEqual(at.strftime("%Y-%m-%dT%H:%M:%SZ"), want, text)

    def test_a_time_it_cannot_be_sure_of_is_no_time(self):
        for text in ("resets Jan 3 at 1pm", "resets 25pm", "resets 1pm (Mars/Base)", "", None):
            self.assertIsNone(stops.reset_at(text, NOW), text)
        c = stops.classify("You've hit your weekly limit · resets Jan 3 at 1pm", NOW)
        self.assertNotIn("resume-at", c["actions"])
        self.assertIn("carry", c["actions"])


class TheCount(unittest.TestCase):
    def setUp(self):
        self.state = Path(tmpdir(self, "friction-"))
        self.n = 0
        self.fixes = self.state / "fixes.json"

    def pane(self, *events, agent="claude", **meta):
        self.n += 1
        d = self.state / "panes" / f"p{self.n}"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps(dict(meta, agent=agent)))
        (d / "events.jsonl").write_text("".join(json.dumps(
            {"seq": i, "at": at, "kind": k, "data": {"reason": r} if r else {}}) + "\n"
            for i, (k, at, r) in enumerate(events)))

    def report(self, **kw):
        return friction.report(self.state, NOW, self.fixes, **kw)

    LIMIT = "You've hit your session limit · resets 1pm (America/Phoenix)"

    def test_counts_by_cause_and_names_one(self):
        for d in (1, 2, 3):
            self.pane(("dead", iso(d), self.LIMIT))
        self.pane(("dead", iso(4), "agent exited rc=1"), ("resumed", iso(4, 1), None), agent="codex")
        self.pane(("dead", iso(40), self.LIMIT))
        r = self.report()
        top = r["items"][0]
        self.assertEqual((r["top"], top["count"], top["lost"], top["before"]),
                         ("usage-limit", 3, 3, 1))
        self.assertEqual((r["items"][1]["cause"], r["items"][1]["lost"]), ("unexplained", 0))

    def test_two_is_not_a_pattern(self):
        self.pane(("dead", iso(1), self.LIMIT))
        self.pane(("dead", iso(2), self.LIMIT))
        self.assertIsNone(self.report()["top"])

    def test_what_is_not_the_operators_friction_is_left_out(self):
        self.pane(("dead", iso(1), "closed by you"))
        self.pane(("dead", iso(1), self.LIMIT), ephemeral=True)
        self.pane(("dead", iso(1), self.LIMIT), challenge_of="p1")
        self.assertEqual(self.report()["items"], [])

    def test_a_failed_retry_is_the_same_stop(self):
        self.pane(("dead", iso(1), self.LIMIT), ("dead", iso(1, 2), "could not resume: agent exited rc=1"),
                  ("dead", iso(1, 60), self.LIMIT))
        self.assertEqual([(i["cause"], i["count"]) for i in self.report()["items"]],
                         [("usage-limit", 2)])

    def test_a_sign_in_nobody_finished_counts(self):
        (self.state / "codex-login.jsonl").write_text("".join(json.dumps(
            {"at": iso(1), "event": e}) + "\n" for e in ("running", "gave-up", "signed-in", "cancelled")))
        self.assertEqual([(i["cause"], i["count"]) for i in self.report()["items"]],
                         [("sign-in-unfinished", 1)])

    def test_the_report_carries_no_reason_text_or_path(self):
        self.pane(("dead", iso(1), "agent exited rc=1: /secret/place token=abc"))
        self.assertNotRegex(json.dumps(self.report()), r"secret|token=")

    # ── notes ──────────────────────────────────────────────────────────────
    def test_a_tap_saves_and_words_can_follow(self):
        i = friction.add_note(self.state, "", {"agent": "codex", "prompt": "do not keep"})
        self.assertEqual(friction.add_note(self.state, "two  clicks\nto copy", note_id=i), i)
        n = self.report()["notes"]
        self.assertEqual([(x["text"], x["where"]) for x in n], [("two clicks to copy", {"agent": "codex"})])
        self.assertEqual(os.stat(self.state / "friction-notes.jsonl").st_mode & 0o777, 0o600)
        friction.close_note(self.state, i)
        self.assertEqual(self.report()["notes"], [])
        with self.assertRaises(ValueError):
            friction.add_note(self.state, "x", note_id="nope")

    # ── did the fix help ───────────────────────────────────────────────────
    def test_a_fix_is_judged_only_when_there_is_enough_to_judge(self):
        def verdict(shipped_days_ago, after):
            for d in self.state.glob("panes/*/events.jsonl"):
                d.unlink()
            for k in range(6):
                self.pane(("dead", iso(shipped_days_ago + 5 + k), self.LIMIT))
            for k in range(after):
                self.pane(("dead", iso(1 + k), self.LIMIT))
            self.fixes.write_text(json.dumps([{"cause": "usage-limit", "what": "w",
                                               "shipped": iso(shipped_days_ago)[:10]}]))
            return self.report()["fixes"][0]["verdict"]
        self.assertIn("too early", verdict(10, 0))
        self.assertEqual(verdict(30, 0), "it helped")
        self.assertEqual(verdict(30, 5), "no better")

    # ── the scheduled line ─────────────────────────────────────────────────
    def test_the_job_speaks_once_per_change(self):
        self.assertIsNone(friction.job(self.report(), self.state))
        for d in (1, 2, 3):
            self.pane(("dead", iso(d), self.LIMIT))
        self.assertIn("Usage limit", friction.job(self.report(), self.state))
        self.assertIsNone(friction.job(self.report(), self.state))
        friction.add_note(self.state, "x")
        self.assertIn("annoying", friction.job(self.report(), self.state))


class TheBrowserHalf(unittest.TestCase):
    def test_the_page(self):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node absent: selftest_friction.mjs did NOT run")
        r = subprocess.run([node, str(Path(__file__).resolve().parent / "selftest_friction.mjs")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
