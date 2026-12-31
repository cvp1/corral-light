"""One reminder per unanswered card (hub.remind_due)."""
import types
import unittest

# Before anything imports sessions or hub (STATE binds at import): never the live store.
from testkit.scratch import default_state  # noqa: E402
default_state()

import hub  # noqa: E402


def pane(pid, perms=(), question=None, title="t"):
    pending = {f"r{i}": {"_gate": {"card": c}, "toolCall": {"title": f"Bash {c}"}}
               for i, c in enumerate(perms)}
    return types.SimpleNamespace(id=pid, title=title, pending=pending, question=question)


class OneReminderPerCard(unittest.TestCase):
    def setUp(self):
        self.st = {"first": {}, "done": set()}
        self.after = hub.REMIND_AFTER_S

    def test_nothing_before_the_wait(self):
        p = pane("a", perms=["c1"])
        self.assertEqual(hub.remind_due([p], 0, self.st, False), [])
        self.assertEqual(hub.remind_due([p], self.after - 1, self.st, False), [])

    def test_one_reminder_then_never_again(self):
        p = pane("a", perms=["c1"])
        hub.remind_due([p], 0, self.st, False)
        due = hub.remind_due([p], self.after, self.st, False)
        self.assertEqual([(k, w, m) for _p, k, w, m in due],
                         [("a:perm:c1", "permission: Bash c1", self.after // 60)])
        self.assertEqual(hub.remind_due([p], self.after * 10, self.st, False), [])

    def test_quiet_hours_hold_it_until_they_end(self):
        p = pane("a", question={"text": "which one?", "at": 5})
        hub.remind_due([p], 0, self.st, True)
        self.assertEqual(hub.remind_due([p], self.after * 20, self.st, True), [])
        due = hub.remind_due([p], self.after * 21, self.st, False)
        self.assertEqual([k for _p, k, _w, _m in due], ["a:q:5"])

    def test_an_answered_card_is_forgotten(self):
        p = pane("a", perms=["c1"])
        hub.remind_due([p], 0, self.st, False)
        p.pending = {}
        self.assertEqual(hub.remind_due([p], self.after, self.st, False), [])
        self.assertEqual(self.st, {"first": {}, "done": set()})

    def test_a_new_card_waits_its_own_time(self):
        p = pane("a", perms=["c1"])
        hub.remind_due([p], 0, self.st, False)
        hub.remind_due([p], self.after, self.st, False)          # c1 reminded
        p.pending["r9"] = {"_gate": {"card": "c2"}, "toolCall": {}}
        self.assertEqual(hub.remind_due([p], self.after + 1, self.st, False), [])
        due = hub.remind_due([p], self.after * 2 + 1, self.st, False)
        self.assertEqual([(k, w) for _p, k, w, _m in due], [("a:perm:c2", "permission: a tool call")])

    def test_an_alert_leads_with_the_description_not_the_command(self):
        cmd = "cd /x && " + "echo y; " * 200
        line = hub.permission_line({"title": cmd, "rawInput": {"command": cmd, "description": "Say y"}})
        self.assertEqual(line, "permission: Say y")
        # No description, or a field that only happens to be called that: the title, cut.
        self.assertLessEqual(len(hub.permission_line({"title": cmd, "rawInput": {"command": cmd}})), 175)
        self.assertEqual(hub.permission_line({"title": "Add event", "rawInput": {"description": "lunch"}}),
                         "permission: Add event")
        self.assertEqual(hub.permission_line({"title": "t", "rawInput": None}), "permission: t")

    def test_the_observer_tick_runs_it(self):
        import inspect
        self.assertIn("_remind_once()", inspect.getsource(hub._observe_once))


if __name__ == "__main__":
    unittest.main()
