"""tests/affected.py: which tests a change selects."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))
import affected  # noqa: E402


class TheSelector(unittest.TestCase):
    def test_a_page_asset_picks_the_page_checks_and_not_the_backend(self):
        got = affected.select(["static/style.css"])
        for r in ("test_browser_files", affected.UI_CHECK, "selftest_review.mjs"):
            self.assertIn(r, got)
        self.assertNotIn("test_panel", got)                 # control: a backend module

    def test_a_backend_module_picks_its_test_and_not_the_page(self):
        got = affected.select(["webpush.py"])
        self.assertIn("test_webpush", got)
        self.assertNotIn("test_browser_files", got)
        self.assertNotIn(affected.UI_CHECK, got)

    def test_hub_adds_the_route_allowlist(self):
        self.assertIn(affected.ROUTE_CHECK, affected.select(["hub.py"]))
        self.assertNotIn(affected.ROUTE_CHECK, affected.select(["webpush.py"]))

    def test_the_shared_core_and_ci_wiring_pick_everything(self):
        every = set(affected.runs())
        self.assertEqual(set(affected.select(["corral_core/acp.py"])), every)
        self.assertEqual(set(affected.select([".github/workflows/ci.yml"])), every)

    def test_docs_and_the_shard_split_pick_nothing(self):
        for f in ("docs/test-runner-plan.md", "README.md", "AGENTS.md",
                  "tests/ci_shard.py", "tests/ci_durations.json"):
            self.assertEqual(affected.select([f]), {}, f)

    def test_a_test_picks_itself(self):
        self.assertEqual(affected.select(["test_webpush.py"]), {"test_webpush": "test_webpush.py"})

    def test_a_named_path_is_a_leaf_not_an_import(self):
        # selftest_daily names panel.py in its text; it must not drag in
        # everything panel.py imports.
        via = affected.deps("selftest_daily.mjs", affected._index())
        self.assertNotIn("corral_core/acp.py", via)

    def test_the_selector_picks_its_own_tests(self):
        self.assertIn("test_affected", affected.select(["tests/affected.py"]))

    def test_the_suite_module_is_never_a_run(self):
        self.assertNotIn(affected.SUITE, affected.runs())


if __name__ == "__main__":
    unittest.main()
