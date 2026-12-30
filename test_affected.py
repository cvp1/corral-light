"""tests/affected.py: which tests a change selects."""
import sys
import re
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


class TheMacGate(unittest.TestCase):
    """CI skips its macOS job only on a clear no."""

    def need(self, *files):
        return affected.mac_needed(list(files))

    def test_a_style_or_page_change_does_not_need_it(self):
        for files in (["static/style.css"], ["static/app.js", "static/index.html"], ["README.md"],
                      ["static/style.css", "test_corral_light.py", "test_rail_foot.py"]):    # PR 78
            self.assertEqual(self.need(*files)[0], False, self.need(*files))

    def test_what_the_mac_tests_reach_needs_it(self):
        for f in ("module_sandbox.py", "modules.py", "module_fetch.py", "test_testrunner.py",
                  "corral_core/acp.py", ".github/workflows/ci.yml", "tests/affected.py"):
            self.assertTrue((affected.ROOT / f).is_file(), f)
            self.assertTrue(self.need("static/style.css", f)[0], f)

    def test_not_knowing_means_yes(self):
        self.assertTrue(self.need()[0], "no changes found (git failed?)")
        self.assertTrue(self.need("static/style.css", "deleted_thing.py")[0])
        self.assertTrue(self.need("spike/package-lock.json")[0])
        self.assertTrue(self.need("skills/corral-update/SKILL.md")[0], "test_update reads its text")

    def test_the_list_is_what_the_mac_job_runs(self):
        yml = (affected.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        job = yml.split("\n  macos:\n")[1].split("\n  secrets:\n")[0]
        ran = set(re.findall(r"\btest_\w+", " ".join(re.findall(r"-m unittest.*", job))))
        self.assertEqual(ran, set(affected.MAC))
        self.assertIn("needs.mac_needed.outputs.run != 'no'", job)


if __name__ == "__main__":
    unittest.main()
