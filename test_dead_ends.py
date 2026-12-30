#!/usr/bin/env python3
"""No dead ends: a message that hands over a command needs a button or a reason.

    python3 test_dead_ends.py
"""
import ast
import re
import unittest
from pathlib import Path

import dead_ends

ROOT = Path(__file__).resolve().parent
# Commands whose own output is a terminal's: handing over another is fine there.
TERMINAL = {"cli.py", "consult.py", "doctor.py", "diagnose.py", "key_cli.py", "hubs_cli.py",
            "worktrees_cli.py", "update.py", "stop.py", "launch.py", "install_service.py",
            "watch.py", "ssh_acp.py", "install_antigravity_acp.py", "modules.py", "dead_ends.py",
            "friction.py"}
_COMMAND = re.compile(
    r"`(?:corral-light|claude|codex|grok|gh|git|npm|brew|python3?)(?=[ `])[^`]*`"   # `grok login`
    r"|(?<!- )\brun `\{\}`"                             # run `{cmd}`
    r"|(?<!last )(?<!not )(?<!to )\brun: \S")           # not signed in — run: {cmd}
# Text for an agent or a file, not for the operator.
_NOT_OPERATOR = ("panel_mcp.py", "progress_mcp.py")


def messages(source):
    """(line, text) of every string in `source` that is not a docstring; an
    f-string's holes read as {}."""
    tree = ast.parse(source)
    skip = set()
    for n in ast.walk(tree):
        body = getattr(n, "body", None)
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and body and \
                isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            skip.add(id(body[0].value))
        if isinstance(n, ast.JoinedStr):
            skip |= {id(c) for c in ast.walk(n) if c is not n}
    for n in ast.walk(tree):
        if id(n) in skip:
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            yield n.lineno, n.value
        elif isinstance(n, ast.JoinedStr):
            yield n.lineno, "".join(c.value if isinstance(c, ast.Constant) else "{}"
                                    for c in n.values)


def handed_over(source):
    return [(line, text) for line, text in messages(source) if _COMMAND.search(text)]


def excuse(name, text):
    return next((why for f, piece, why in dead_ends.ROWS if f == name and piece in text), None)


class NoDeadEnds(unittest.TestCase):
    def found(self):
        for f in sorted(ROOT.glob("*.py")):
            if f.name.startswith("test_") or f.name in TERMINAL or f.name in _NOT_OPERATOR:
                continue
            for line, text in handed_over(f.read_text(encoding="utf-8")):
                yield f.name, line, text

    def test_every_command_handed_over_has_a_button_or_a_reason(self):
        bad = [f"{n}:{line}: {' '.join(t.split())[:140]}"
               for n, line, t in self.found() if not excuse(n, t)]
        self.assertEqual(bad, [], "\nThese tell someone to run a command. Give them a button "
                                  "that does it, then say so in dead_ends.py (or say there why "
                                  "there cannot be one):\n" + "\n".join(bad))

    def test_the_debt_only_goes_down(self):
        debt = [r for r in dead_ends.ROWS if r[2].startswith("debt:")]
        self.assertLessEqual(len(debt), dead_ends.DEBT_MAX)
        self.assertEqual(len(debt), dead_ends.DEBT_MAX,
                         "a debt was paid: lower DEBT_MAX so it cannot come back")

    def test_no_row_outlives_its_message(self):
        texts = {}
        for n, _line, t in self.found():
            texts.setdefault(n, []).append(t)
        stale = [r[:2] for r in dead_ends.ROWS if not any(r[1] in t for t in texts.get(r[0], []))]
        self.assertEqual(stale, [], "no message says this any more; remove the row")
        for _f, _p, why in dead_ends.ROWS:
            self.assertRegex(why, r"^(button|reason|debt): \S")

    def test_the_rule_sees_a_new_dead_end(self):
        """Controls: it must catch the shape that started this, and leave
        ordinary text alone."""
        self.assertTrue(handed_over('x = f"not logged in — run: {cmd}"'))
        self.assertTrue(handed_over('x = f"sign in: `grok login`, then retry"'))
        self.assertTrue(handed_over('x = f"{a} — run `{cmd}` there"'))
        self.assertFalse(handed_over('"""Run `grok login` by hand."""\nx = "last run: today"'))
        self.assertFalse(handed_over('x = "bubblewrap did not run: "'))
        self.assertIsNone(excuse("hub.py", "run `grok login`"))


if __name__ == "__main__":
    unittest.main()
