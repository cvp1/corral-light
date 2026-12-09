#!/usr/bin/python3
"""Tests for features ported from full Corral: roles, scheduled prompts
(schedule.py), transcript search, port. Collected by test_corral_light.py.
"""
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path

from testkit.scratch import default_state, tmpdir  # noqa: E402
default_state("corral-light-test-")
ROOT = Path(__file__).resolve().parent


class Roles(unittest.TestCase):
    def setUp(self):
        import roles
        self.roles = roles
        self.dir = Path(tmpdir(self, "corral-light-roles-"))
        self.fields = {"id": "reviewer", "description": "a strict code reviewer",
                       "personality": "blunt", "does": "reviews diffs",
                       "expects": "findings with file:line", "data_class": "internal",
                       "lane": "claude", "posture": "strict"}

    def test_create_load_and_digest(self):
        r = self.roles.create(dict(self.fields), rdir=self.dir)
        self.assertEqual((r.lane, r.posture, r.data_class), ("claude", "strict", "internal"))
        self.assertIn("You are working as `reviewer`", r.preamble)
        again = self.roles.load("reviewer", self.dir)
        self.assertEqual(r.sha256, again.sha256)
        (self.dir / "prompts" / "reviewer.md").write_text("changed instructions")
        self.assertNotEqual(self.roles.load("reviewer", self.dir).sha256, r.sha256,
                            "the digest missed a preamble-only change")

    def test_create_never_overwrites_and_leaves_nothing_on_refusal(self):
        self.roles.create(dict(self.fields), rdir=self.dir)
        with self.assertRaises(self.roles.RoleError):
            self.roles.create(dict(self.fields), rdir=self.dir)
        bad = dict(self.fields, id="bad-one", data_class="secret")
        with self.assertRaises(self.roles.RoleError):
            self.roles.create(bad, rdir=self.dir)
        self.assertFalse((self.dir / "bad-one.toml").exists())

    def test_refused_keys_are_named(self):
        (self.dir / "prompts").mkdir(parents=True)
        (self.dir / "prompts" / "x.md").write_text("do it")
        (self.dir / "sched.toml").write_text(
            'schema = 1\ndescription = "a scheduled thing"\ndata_class = "public"\n'
            'prompt_file = "prompts/x.md"\nschedule = "0 6 * * *"\n')
        with self.assertRaises(self.roles.RoleError) as ar:
            self.roles.load("sched", self.dir)
        self.assertIn("cadence belongs to the job", str(ar.exception))
        rows = self.roles.list_roles(self.dir)
        self.assertIn("error", rows[0], "a broken role was skipped, not reported")

    def test_prompt_file_cannot_escape(self):
        (self.dir / "esc.toml").parent.mkdir(parents=True, exist_ok=True)
        (self.dir / "esc.toml").write_text(
            'schema = 1\ndescription = "escaping role"\ndata_class = "public"\n'
            'prompt_file = "../../etc/passwd"\n')
        with self.assertRaises(self.roles.RoleError) as ar:
            self.roles.load("esc", self.dir)
        self.assertIn("escapes", str(ar.exception))

    def test_the_39_reader_is_strict(self):
        p = self.roles._parse_flat
        self.assertEqual(p('# c\nschema = 1\ndescription = "a \\"q\\" b"\n'),
                         {"schema": 1, "description": 'a "q" b'})
        for bad in ('[table]\n', 'a = [1,2]\n', 'a = "x"\na = "y"\n', "a = 'lit'\n"):
            with self.assertRaises(ValueError, msg=bad):
                p(bad)

    def test_tomlmini_parity_on_the_rig_template_and_role_files(self):
        """The strict reader and tomllib agree on every file Corral writes: the rig
        template, a role file from create(), and a rig with hostile values.
        """
        import tomllib
        from corral_core import rigs, tomlmini
        texts = [(ROOT / "corral_core" / "rig.example.toml").read_text()]
        self.roles.create(dict(self.fields, id="parity",
                               description='a "quoted" role, tab\there'),
                          rdir=self.dir)
        texts.append((self.dir / "parity.toml").read_text())
        texts.append(rigs.compose([{"id": "a", "agent": "claude", "cwd": "/tmp",
                                    "prompt": 'x"\n[[seat]]\nid = "evil"\u0007\u00e9\\'}]))
        for t in texts:
            self.assertEqual(tomlmini.loads_strict(t), tomllib.loads(t), t[:80])
        # a newline in a value stays in the value; it never starts a table
        self.assertEqual(len(tomlmini.loads_strict(texts[-1])["seat"]), 1)

    def test_a_newline_cannot_inject_a_key(self):
        f = dict(self.fields, id="inject", lane="", posture="",
                 description='quoted" schedule = "0 6 * * *')
        r = self.roles.create(f, rdir=self.dir)       # loads: the quote was escaped
        self.assertEqual(r.description, 'quoted" schedule = "0 6 * * *')
        with self.assertRaises(self.roles.RoleError):  # a newline is refused outright
            self.roles.create(dict(f, id="inject-two",
                                   description='x"\nschedule = "y'), rdir=self.dir)

    def test_resolve_says_what_it_did_not_apply(self):
        import sessions
        sessions.AGENTS["fakerole"] = {"label": "FakeRole", "argv": [sys.executable],
                                       "posture_via_config_dir": False}
        self.addCleanup(sessions.AGENTS.pop, "fakerole", None)
        self.roles.create(dict(self.fields, lane=""), rdir=self.dir)
        r = self.roles.resolve("reviewer", lane="fakerole", rdir=self.dir)
        self.assertIsNone(r.posture)
        self.assertTrue(any("NOT applied" in n for n in r.notes))
        self.assertTrue(any("recorded, not enforced" in n for n in r.notes))
        with self.assertRaises(self.roles.RoleError):
            self.roles.resolve("reviewer", lane="host:box", rdir=self.dir)

    def test_compose_refuses_rather_than_clips(self):
        with self.assertRaises(self.roles.RoleError):
            self.roles.compose("x" * 10, "y" * (self.roles.MAX_PROMPT() + 1))

    def test_the_role_survives_a_restart(self):
        import sessions
        m = sessions.Manager.__new__(sessions.Manager)
        p = sessions.Pane.__new__(sessions.Pane)
        meta = {"id": "rolepane1", "agent": "claude", "cwd": str(self.dir),
                "role": "reviewer", "role_sha": "abc", "role_delivery": "preamble"}
        m.panes, m.subscribers, m._lock = {}, [], threading.Lock()
        p = sessions.Pane.from_meta(meta, m)
        self.addCleanup(lambda: p._log and p._log.close())
        self.assertEqual((p.role, p.role_sha, p.role_delivery),
                         ("reviewer", "abc", "preamble"))
        self.assertEqual(p.snapshot()["role"], "reviewer")

    def test_the_dialog_offers_roles_and_the_hub_serves_them(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="f-role"', html)
        hub = (ROOT / "hub.py").read_text(encoding="utf-8")
        self.assertIn('"/api/session/roles"', hub)


class Later(unittest.TestCase):
    """schedule.py: scheduled prompts."""

    def setUp(self):
        from test_resilience import FakeLaneCase
        import schedule
        self.later = schedule
        # Borrow the fake-lane Manager the resilience tests use.
        self.case = FakeLaneCase("run")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.mgr = self.case.mgr
        self.dir = self.case.agent_dir
        self.s = schedule.Scheduler(self.mgr, Path(tmpdir(self)) / "schedule.json")

    def iso(self, **delta):
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) + timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_add_refuses_now_not_at_six_am(self):
        for kw, why in ((dict(agent="nope"), "unknown agent"),
                        (dict(prompt=""), "needs a prompt"),
                        (dict(when=self.iso(hours=-5)), "well past"),
                        (dict(action="remind"), "no attention queue"),
                        (dict(posture="readonly"), "unknown posture"),
                        (dict(repeat="hourly"), "unknown repeat")):
            args = dict(agent="fake", cwd=self.dir, prompt="hi", when=self.iso(minutes=5))
            args.update(kw)
            with self.assertRaises(ValueError, msg=kw) as ar:
                self.s.add(**args)
            self.assertIn(why, str(ar.exception))

    def test_a_due_job_opens_a_pane_and_sends_then_retires(self):
        j = self.s.add("fake", self.dir, "remember fig", self.iso(seconds=-5))
        self.s.tick()
        self.assertEqual(self.s.list(), [], "a fired one-shot stayed on the queue")
        p = next(iter(self.mgr.panes.values()))
        from test_resilience import wait_for
        self.assertTrue(wait_for(lambda: "ok" in self.case.texts(p)))
        self.assertTrue(any("scheduled job" in (e["data"].get("text") or "")
                            for e in p.events if e["kind"] == "note"))
        self.assertTrue(json.loads(self.s.path.read_text()) == {"jobs": []})
        self.assertEqual(j["title"], "remember fig")

    def test_a_stale_job_is_skipped_loudly_and_kept_as_a_record(self):
        from datetime import datetime, timedelta, timezone
        j = self.s.add("fake", self.dir, "too late", self.iso(minutes=1))
        later_now = datetime.now(timezone.utc) + timedelta(hours=5)
        self.s.tick(now=later_now)
        rec = self.s.list()[0]
        self.assertTrue(rec["failed"])
        self.assertIn("missed", rec["last_error"])
        self.assertEqual(self.mgr.panes, {}, "a stale job stampeded")

    def test_a_daily_walks_to_the_next_future_slot(self):
        j = self.s.add("fake", self.dir, "morning", self.iso(seconds=-30), repeat="daily")
        self.s.tick()
        rec = self.s.list()[0]
        from datetime import datetime, timezone
        nxt = self.later.parse_when(rec["at"])
        self.assertGreater(nxt, datetime.now(timezone.utc))
        self.assertLess((nxt - datetime.now(timezone.utc)).total_seconds(), 86400)

    def test_a_job_turned_off_is_kept_and_passed_over(self):
        from datetime import datetime, timedelta, timezone
        j = self.s.add("fake", self.dir, "morning", self.iso(seconds=-30), repeat="daily")
        self.assertTrue(self.s.set_paused(j["id"], True)["paused"])
        self.assertEqual(self.s.tick(), [], "an off job fired")
        self.assertEqual(self.mgr.panes, {})
        rec = self.s.list()[0]
        self.assertIsNone(rec["last"], "an off job was settled as if it ran")
        self.assertTrue(json.loads(self.s.path.read_text())["jobs"][0]["paused"],
                        "off did not survive a restart")
        # Back on: the next future slot, never a late run of the one it slept through.
        on = self.s.set_paused(j["id"], False)
        self.assertNotIn("paused", on)
        self.assertGreater(self.later.parse_when(on["at"]), datetime.now(timezone.utc))
        self.assertEqual(self.s.tick(), [])
        self.assertEqual(self.mgr.panes, {})

    def test_turning_on_refuses_what_cannot_run(self):
        from datetime import datetime, timedelta, timezone
        once = self.s.add("fake", self.dir, "once", self.iso(minutes=1))
        self.s.set_paused(once["id"], True)
        # Off across a hub that was down for hours: not missed, not failed.
        self.s.tick(now=datetime.now(timezone.utc) + timedelta(hours=5))
        self.assertNotIn("failed", self.s.list()[0])
        next(x for x in self.s.jobs if x["id"] == once["id"])["at"] = self.iso(minutes=-1)
        with self.assertRaises(ValueError) as ar:
            self.s.set_paused(once["id"], False)
        self.assertIn("passed while it was off", str(ar.exception))
        self.assertTrue(self.s.list()[0]["paused"], "a refused switch still turned it on")
        with self.assertRaises(ValueError):
            self.s.set_paused("s-nope", True)
        stale = self.s.add("fake", self.dir, "too late", self.iso(minutes=1))
        self.s.tick(now=datetime.now(timezone.utc) + timedelta(hours=5))
        with self.assertRaises(ValueError) as ar:
            self.s.set_paused(stale["id"], True)
        self.assertIn("record", str(ar.exception))
        # Off then on before its time: it still runs.
        soon = self.s.add("fake", self.dir, "soon", self.iso(minutes=5))
        self.s.set_paused(soon["id"], True)
        self.assertEqual(self.s.set_paused(soon["id"], False)["at"], soon["at"])

    def test_a_nudge_never_queues_behind_a_permission(self):
        p = self.mgr.create("fake", self.dir)
        self.s.add("", "", "hello", self.iso(seconds=-5), action="nudge", pane_id=p.id)
        p.pending["r1"] = {}                 # blocked at a consent gate
        self.s.tick()
        rec = self.s.list()[0]
        self.assertIn("permission gate", rec["last_error"])
        self.assertEqual(p._queue, [])

    def test_a_run_that_did_not_happen_raises_the_alert(self):
        """A failed or missed run has no pane to report through: on_miss is
        the hub's alert. A run that worked never calls it; a broken alert
        never stops the ticker."""
        got = []
        self.s.on_miss = got.append
        p = self.mgr.create("fake", self.dir)
        self.s.add("", "", "hello", self.iso(seconds=-5), action="nudge", pane_id=p.id,
                   repeat="daily")
        p.pending["r1"] = {}
        self.s.tick()
        self.assertEqual(len(got), 1)
        self.assertIn("permission gate", got[0]["last_error"])
        self.assertEqual(got[0]["repeat"], "daily", "a repeat's failure alerts too")
        # A run that worked: no alert.
        got.clear()
        self.s.add("fake", self.dir, "remember fig", self.iso(seconds=-5))
        self.s.on_miss = got.append
        due = [j for j in self.s.jobs if j.get("action") == "start"]
        for j in due:
            self.s._fire(j); self.s._settle(j)
        self.assertEqual(got, [])
        # Missed while down: alerts. A raising alert is swallowed.
        j = self.s.add("fake", self.dir, "late", self.iso(minutes=5))
        with self.s._lock:
            j["at"] = self.iso(hours=-5)
        def boom(job):
            raise RuntimeError("alert broke")
        self.s.on_miss = boom
        self.s.tick()                                    # must not raise
        rec = [x for x in self.s.list() if x["id"] == j["id"]][0]
        self.assertIn("missed while Corral Light was down", rec["last_error"])

    def test_a_role_is_inlined_when_armed(self):
        import roles
        rdir = Path(tmpdir(self))
        os.environ["CORRAL_LIGHT_ROLES_DIR"] = str(rdir)
        self.addCleanup(os.environ.pop, "CORRAL_LIGHT_ROLES_DIR", None)
        roles.create({"id": "nightly", "description": "a nightly summariser",
                      "personality": "brief", "does": "summarise", "expects": "bullets",
                      "data_class": "public"}, rdir=rdir)
        j = self.s.add("fake", self.dir, "summarise", self.iso(minutes=5), role="nightly")
        self.assertTrue(j["prompt"].startswith("You are working as `nightly`"))
        self.assertTrue(j["prompt"].endswith("summarise"))
        self.assertEqual(j["title"], "summarise")
        (rdir / "prompts" / "nightly.md").write_text("EDITED AFTER ARMING")
        self.assertNotIn("EDITED", self.s.list()[0]["prompt"])


class TranscriptSearch(unittest.TestCase):
    """transcripts.py — search and a mechanical digest over events.jsonl."""

    def setUp(self):
        import transcripts
        from datetime import datetime, timezone
        self.t = transcripts
        self.state = Path(tmpdir(self, "corral-light-fts-"))
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def pane(pid, events, meta=True, closed=False):
            d = self.state / "panes" / pid
            d.mkdir(parents=True)
            if meta:
                (d / "meta.json").write_text(json.dumps({
                    "id": pid, "title": f"title {pid}", "agent": "grok",
                    "cwd": "/w", "closed": closed}))
            with (d / "events.jsonl").open("w") as fh:
                for i, (k, data) in enumerate(events, 1):
                    fh.write(json.dumps({"seq": i, "at": now, "pane": pid,
                                         "kind": k, "data": data}) + "\n")
        pane("live1", [("user", {"text": "look at the cookie"}),
                       ("text", {"text": "the route "}), ("text", {"text": "refused it"}),
                       ("tool", {"id": "t1", "title": "Edit hub.py", "kind": "edit",
                                 "status": "completed", "locations": [{"path": "/w/hub.py"}]}),
                       ("permission", {"requestId": "r1", "rawInput": {"command": "SECRETPAYLOAD"}}),
                       ("permission_answered", {"requestId": "r1"}),
                       ("turn_end", {})])
        pane("arch1", [("user", {"text": "archived zebra words"})], closed=True)
        pane("nometa", [("user", {"text": "orphan quokka"})], meta=False)
        self.t.refresh(force=True, state_dir=self.state)

    def test_a_phrase_across_chunks_is_found(self):
        hits = self.t.search("route refused", state_dir=self.state)["hits"]
        self.assertEqual([h["pane"] for h in hits], ["live1"])
        self.assertIn("‹", hits[0]["snippet"])

    def test_archived_and_metaless_panes_are_searchable(self):
        h = self.t.search("zebra", state_dir=self.state)["hits"]
        self.assertTrue(h and h[0]["closed"])
        h = self.t.search("quokka", state_dir=self.state)["hits"]
        self.assertTrue(h and h[0]["metaless"])

    def test_a_consent_payload_is_not_search_material(self):
        self.assertEqual(self.t.search("SECRETPAYLOAD", state_dir=self.state)["hits"], [])

    def test_user_text_is_never_fts_syntax(self):
        out = self.t.search('cookie" OR "*', state_dir=self.state)
        self.assertNotIn("error", out)

    def test_the_digest_counts_from_events(self):
        text = self.t.digest(24, state_dir=self.state, live={"live1"})
        self.assertIn("## title live1 — grok · /w · live", text)
        self.assertIn("- turns: 1", text)
        self.assertIn("- tools: 1 calls", text)
        self.assertIn("permissions: 1 asked · 1 answered · 0 expired", text)
        self.assertNotIn("Docket", text)

    def test_it_reads_lights_state_not_the_full_corrals(self):
        src = (ROOT / "transcripts.py").read_text(encoding="utf-8")
        self.assertIn('"CORRAL_LIGHT_STATE"', src)
        self.assertNotIn("import close", src)


class PortAConversation(unittest.TestCase):
    """port.py — carry a transcript to another lane; bound to the previewed sha."""

    def setUp(self):
        from test_resilience import FakeLaneCase, wait_for
        self.wait_for = wait_for
        self.case = FakeLaneCase("run")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.mgr, self.dir = self.case.mgr, self.case.agent_dir
        import port
        self.port = port

    def _src(self):
        p = self.mgr.create("fake", self.dir)
        p.send("remember walnut")
        self.assertTrue(self.wait_for(lambda: self.case.turn_ends(p) == 1))
        p._on_permission({"requestId": "r9", "toolCall": {"rawInput": {"cmd": "PERMSECRET"}},
                          "options": []})
        p.pending.clear()
        return p

    def test_preview_then_port_delivers_the_exact_pack(self):
        src = self._src()
        pack = self.mgr.port_preview(src.id, "fake")
        self.assertIn("## The original ask\nremember walnut", pack["text"])
        self.assertNotIn("PERMSECRET", pack["text"], "a consent payload was carried")
        self.assertEqual(pack["text"], pack["text"].strip())
        r = self.mgr.port(src.id, "fake", sha=pack["sha"])
        self.assertTrue(r["delivered"], r["error"])
        dst = r["pane"]
        self.assertEqual(dst.ported_from["pane"], src.id)
        self.assertTrue(dst.ported_from["delivered"])
        self.assertEqual(dst.title, src.title)
        users = [e["data"]["text"] for e in dst.events if e["kind"] == "user"]
        self.assertEqual(users, [pack["text"]], "what was sent is not what was previewed")
        self.assertTrue(self.wait_for(lambda: self.case.turn_ends(dst) == 1))
        self.assertEqual(dst.snapshot()["portedFrom"]["agent"], "fake")

    def test_the_carry_asks_for_the_exact_model_picked(self):
        # Without this the new pane ran the lane's default (fable), not the
        # opus the source pane and the operator's pick named.
        src = self._src()
        pack = self.mgr.port_preview(src.id, "fake")
        r = self.mgr.port(src.id, "fake", sha=pack["sha"], model=" opus ", effort="high")
        snap = r["pane"].snapshot()
        self.assertEqual((snap["wantModel"], snap["wantEffort"]), ("opus", "high"))
        # The fake lane offers no models: the pane says so, never pretends.
        self.assertTrue(self.wait_for(lambda: any(
            "model" in (e.get("data") or {}).get("text", "")
            for e in r["pane"].events if e["kind"] == "note")))

    def test_no_pick_leaves_the_lane_default(self):
        src = self._src()
        pack = self.mgr.port_preview(src.id, "fake")
        snap = self.mgr.port(src.id, "fake", sha=pack["sha"], model="", effort=None)["pane"].snapshot()
        self.assertEqual((snap["wantModel"], snap["wantEffort"]), (None, None))

    def test_a_stale_or_missing_sha_refuses(self):
        src = self._src()
        pack = self.mgr.port_preview(src.id, "fake")
        with self.assertRaises(ValueError):
            self.mgr.port(src.id, "fake", sha="")
        src.send("one more turn")
        self.assertTrue(self.wait_for(lambda: self.case.turn_ends(src) == 2))
        with self.assertRaises(ValueError) as ar:
            self.mgr.port(src.id, "fake", sha=pack["sha"])
        self.assertIn("out of date", str(ar.exception))

    def test_structural_refusals_and_the_injected_gate(self):
        self.assertIn("shell", self.port.refuse_target("fake", {"label": "F"},
                                                       source_agent="host:box"))
        self.assertIn("SSH", self.port.refuse_target("host:box", {}))
        self.assertIn("no such lane", self.port.refuse_target("nope", None))
        from corral_core import sessions as core
        real = core.TRANSFER_GATE
        core.TRANSFER_GATE = lambda s, d: "policy says no"
        try:
            self.assertEqual(self.port.refuse_target("fake", {"label": "F"},
                                                     src_pane=object()), "policy says no")
        finally:
            core.TRANSFER_GATE = real

    def test_export_then_import_lands_an_archived_pane(self):
        src = self._src()
        b = self.port.export(src.id, state_dir=src.dir.parent.parent)
        self.assertNotIn("acp_session", b["meta"])
        state = Path(tmpdir(self))
        new_id = self.port.import_bundle(json.loads(json.dumps(b)), state_dir=state)
        meta = json.loads((state / "panes" / new_id / "meta.json").read_text())
        self.assertTrue(meta["closed"])
        self.assertTrue(meta["ported_from"]["imported"])
        with self.assertRaises(ValueError):
            self.port.import_bundle(dict(b, events=[{"seq": 1, "kind": "user",
                                                     "data": ["bad"]}]), state_dir=state)


if __name__ == "__main__":
    unittest.main()


class ComposeTask(unittest.TestCase):
    """sessions.compose_task: New's first message and its pinned goal."""

    def test_task_done_and_preamble(self):
        import sessions
        self.assertEqual(sessions.compose_task("", "x"), ("", None))
        self.assertEqual(sessions.compose_task("  \n ", None), ("", None))
        text, goal = sessions.compose_task(" fix it \n", "  tests\n pass ")
        self.assertEqual(text, "fix it\n\nDone when: tests pass\n\n" + sessions.ORACLE_NOTE)
        self.assertEqual(goal, {"task": "fix it", "done": "tests pass"})
        text, goal = sessions.compose_task("fix it", "", preamble="ROLE\n")
        self.assertEqual(text, "ROLE\n\n---\n\nfix it")       # no finish line: no note
        self.assertIsNone(goal["done"])

    def test_the_goal_is_bounded_and_an_oversize_task_refused(self):
        import sessions
        _, goal = sessions.compose_task("x" * 1000, "y" * 1000)
        self.assertEqual((len(goal["task"]), len(goal["done"])),
                         (sessions.GOAL_TASK_CHARS, sessions.GOAL_DONE_CHARS))
        with self.assertRaises(ValueError):
            sessions.compose_task("x" * (sessions.TASK_MAX + 1))


FAKE_SEED_SYNC = '''
import json, os, re, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.yml"
def load_jobs():
    jobs, cur, fold = [], None, None
    for raw in MANIFEST.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line == "jobs:":
            continue
        m = re.match(r"- name: (.*)", line)
        if m:
            cur = {"name": m.group(1)}; jobs.append(cur); fold = None; continue
        m = re.match(r"(\\w+): (.*)", line)
        if m and cur is not None:
            k, v = m.group(1), m.group(2).strip('"')
            fold = k if v == ">-" else None
            cur[k] = "" if v == ">-" else v
        elif fold:
            cur[fold] = (cur[fold] + " " + line).strip()
        else:
            sys.exit("bad manifest line: " + line)
    return jobs
if __name__ == "__main__":
    if (HERE / "refuse").exists():
        print("RISK: refusing", file=sys.stderr); sys.exit(2)
    (HERE / "installed.json").write_text(json.dumps([j["name"] for j in load_jobs()]))
'''

FAKE_SEED_SWITCHES = '''
import json
from pathlib import Path
PATH = Path(__file__).resolve().parent / "switches.json"
def _load():
    try: return json.loads(PATH.read_text())
    except (OSError, ValueError): return {}
def load_strict(): return _load(), None
def disabled_jobs(): return set(_load().get("disabled", []))
def set_disabled(job, disabled, *, why=None, owner=None):
    d = _load(); cur = set(d.get("disabled", [])); r = d.get("reasons", {})
    if disabled: cur.add(job); r[job] = {"why": why, "owner": owner, "until": "2099-01-01"}
    else: cur.discard(job); r.pop(job, None)
    PATH.write_text(json.dumps({"disabled": sorted(cur), "reasons": r}))
'''

FAKE_SEED_MANIFEST = """# the scheduler's source of truth
jobs:
  - name: alpha
    schedule: "*/10 * * * *"
    command: >-
      /usr/bin/python3 log_run.py --job alpha --
      /usr/bin/python3 alpha.py

  # beta backs things up nightly
  - name: beta
    schedule: "0 2 * * *"
    command: >-
      /bin/sh beta.sh

  - name: gamma
    schedule: "30 6 * * 1"
    command: >-
      /bin/sh gamma.sh
"""


class HostJobs(unittest.TestCase):
    """hostjobs.py: this machine's Seed scheduler on the Scheduled jobs page.
    Driven against a stand-in Seed: its own sync and switches do the work."""

    def setUp(self):
        import sqlite3
        import hostjobs
        self.h = hostjobs
        self.root = Path(tmpdir(self)) / "seed"
        (self.root / "scheduler").mkdir(parents=True)
        (self.root / "observability" / "data").mkdir(parents=True)
        (self.root / "scheduler" / "sync.py").write_text(FAKE_SEED_SYNC)
        (self.root / "observability" / "switches.py").write_text(FAKE_SEED_SWITCHES)
        self.manifest = self.root / "scheduler" / "manifest.yml"
        self.manifest.write_text(FAKE_SEED_MANIFEST)
        os.chmod(self.manifest, 0o600)
        (self.root / "observability" / "freshness.json").write_text(json.dumps(
            {"_comment": "c", "jobs": {n: {"max_age": "1h"} for n in ("alpha", "beta", "gamma")}}))
        c = sqlite3.connect(self.root / "observability" / "data" / "runs.db")
        c.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, job TEXT, started_at TEXT, "
                  "ok INTEGER, summary TEXT, error_tail TEXT)")
        c.executemany("INSERT INTO runs (job, started_at, ok, summary, error_tail) VALUES (?,?,?,?,?)",
                      [("alpha", "2026-11-26T10:00:00+00:00", 1, "old", None),
                       ("alpha", "2026-11-27T10:00:00+00:00", 1, "fine", None),
                       ("beta", "2026-11-27T09:00:00+00:00", 0, "", "disk full")])
        c.commit(); c.close()
        self.state = Path(tmpdir(self)) / "state"
        keep = {k: os.environ.get(k) for k in ("CORRAL_SEED_ROOT", "CC_OBS_DB")}
        os.environ["CORRAL_SEED_ROOT"] = str(self.root)
        os.environ.pop("CC_OBS_DB", None)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None
                                 else os.environ.__setitem__(k, v) for k, v in keep.items()])

    def jobs(self):
        return {j["name"]: j for j in self.h.list_jobs()["jobs"]}

    def test_no_seed_is_not_an_error(self):
        os.environ["CORRAL_SEED_ROOT"] = str(self.root / "nope")
        self.assertEqual(self.h.list_jobs(), {"available": False, "jobs": [], "error": ""})
        with self.assertRaises(ValueError):
            self.h.set_paused("alpha", True)

    def test_the_list_is_the_manifest_with_each_jobs_newest_run(self):
        d = self.h.list_jobs()
        self.assertTrue(d["available"])
        self.assertEqual([j["name"] for j in d["jobs"]], ["alpha", "beta", "gamma"])
        j = self.jobs()
        self.assertEqual(j["alpha"]["schedule"], "*/10 * * * *")
        self.assertEqual((j["alpha"]["last"], j["alpha"]["last_ok"]),
                         ("2026-11-27T10:00:00+00:00", True))
        self.assertEqual((j["beta"]["last_ok"], j["beta"]["last_note"]), (False, "disk full"))
        self.assertIsNone(j["gamma"]["last"])

    def test_off_and_on_are_seeds_own_switch(self):
        self.h.set_paused("beta", True)
        sw = json.loads((self.root / "observability" / "switches.json").read_text())
        self.assertEqual(sw["disabled"], ["beta"])
        self.assertIn("Scheduled jobs page", sw["reasons"]["beta"]["why"])
        self.assertIsNone(sw["reasons"]["beta"]["owner"], "the owner is Seed's to default")
        j = self.jobs()["beta"]
        self.assertTrue(j["paused"])
        self.assertEqual(j["until"], "2099-01-01")
        self.assertEqual(self.manifest.read_text(), FAKE_SEED_MANIFEST, "off edited the manifest")
        self.h.set_paused("beta", False)
        self.assertFalse(self.jobs()["beta"]["paused"])
        for bad in ("nope", "../x", ""):
            with self.assertRaises(ValueError, msg=bad):
                self.h.set_paused(bad, True)

    def test_delete_goes_through_the_manifest_and_seeds_sync(self):
        self.h.set_paused("beta", True)
        r = self.h.remove("beta", self.state)
        text = self.manifest.read_text()
        self.assertNotIn("beta", text, "the entry or its own comment stayed")
        self.assertIn("# the scheduler's source of truth", text)
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(self.jobs()), ["alpha", "gamma"])
        self.assertEqual(json.loads((self.root / "scheduler" / "installed.json").read_text()),
                         ["alpha", "gamma"], "Seed's sync was not run")
        fresh = json.loads((self.root / "observability" / "freshness.json").read_text())
        self.assertEqual(sorted(fresh["jobs"]), ["alpha", "gamma"])
        self.assertEqual(fresh["_comment"], "c")
        self.assertEqual(json.loads((self.root / "observability" / "switches.json")
                                    .read_text())["disabled"], [])
        kept = Path(r["saved"])
        self.assertEqual(kept.parent, self.state / "hostjobs-removed")
        self.assertIn("# beta backs things up nightly", kept.read_text())
        self.assertIn("/bin/sh beta.sh", kept.read_text())
        # The last entry, with no entry after it.
        self.h.remove("gamma", self.state)
        self.assertEqual(sorted(self.jobs()), ["alpha"])

    def test_a_sync_that_refuses_puts_the_job_back(self):
        (self.root / "scheduler" / "refuse").write_text("")
        with self.assertRaises(ValueError) as ar:
            self.h.remove("alpha", self.state)
        self.assertIn("put back", str(ar.exception))
        self.assertEqual(self.manifest.read_text(), FAKE_SEED_MANIFEST)
        self.assertIn("alpha", json.loads(
            (self.root / "observability" / "freshness.json").read_text())["jobs"])

    def test_the_hub_has_the_routes_and_imports_nothing_of_seed(self):
        hub = (ROOT / "hub.py").read_text(encoding="utf-8")
        for route in ("/api/session/hostjobs", "/api/session/hostjobs/pause",
                      "/api/session/hostjobs/remove"):
            self.assertIn(f'"{route}"', hub)
        src = (ROOT / "hostjobs.py").read_text(encoding="utf-8")
        self.assertNotIn("import sync", src)
        self.assertNotIn("import switches", src)
