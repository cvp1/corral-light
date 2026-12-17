#!/usr/bin/python3
"""Tests for the local agent lane (`codex-local`): Codex's agent on this
host's own OpenAI-compatible model server.

What must hold: the provider config names only the local URL and asks for no
OpenAI login; the lane is unavailable, with a reason, until the server offers
the model; and the model menu never offers OpenAI's cloud presets.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testkit.scratch import default_state  # noqa: E402
default_state("corral-light-test-")
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import codex_launcher  # noqa: E402
import consult  # noqa: E402
import sessions  # noqa: E402

LOCAL_ENV = {"CORRAL_OLLAMA_URL": "http://127.0.0.1:1235/",
             "CORRAL_OLLAMA_API": "openai",
             "CORRAL_OLLAMA_MODEL": "gpt-oss-20b"}

MODEL_OPTIONS = [{"id": "model", "name": "Model", "currentValue": "gpt-oss-20b",
                  "options": [{"value": "gpt-oss-20b", "name": "Oss 20b"},
                              {"value": "gpt-6.1-sol", "name": "6.1 Sol"},
                              {"value": "gpt-6-astra", "name": "6 Astra"}]},
                 {"id": "mode", "name": "Mode", "currentValue": "agent",
                  "options": [{"value": "read-only", "name": "Read-only"},
                              {"value": "agent", "name": "Auto review"}]}]


TEMPLATE = {"slug": "cloud-top", "visibility": "list", "priority": 1,
            "base_instructions": "You are a coding agent."}


class TheLocalModelCatalog(unittest.TestCase):
    """Codex prints "Model metadata for `<id>` not found" for any model its
    catalog lacks; the launcher hands it a catalog naming the local model."""

    def test_template_is_the_listed_entry_with_instructions_and_lowest_priority(self):
        bundled = {"models": [
            dict(TEMPLATE, slug="hidden", visibility="none", priority=0),
            dict(TEMPLATE, slug="no-instructions", priority=0, base_instructions=None),
            dict(TEMPLATE, slug="second", priority=5),
            dict(TEMPLATE, slug="first", priority=2)]}
        self.assertEqual(codex_launcher.catalog_template(bundled)["slug"], "first")

    def test_no_usable_template_means_no_catalog(self):
        for bundled in (None, {}, {"models": "x"}, {"models": [dict(TEMPLATE, visibility="none")]}):
            self.assertIsNone(codex_launcher.catalog_template(bundled))
            with tempfile.TemporaryDirectory() as d:
                self.assertIsNone(codex_launcher.write_local_catalog(Path(d), "m", None, bundled))

    def test_the_entry_is_neutral_and_carries_the_real_window(self):
        e = codex_launcher.local_model_entry("gpt-oss-20b", TEMPLATE, 131072)
        self.assertEqual((e["slug"], e["context_window"], e["max_context_window"]),
                         ("gpt-oss-20b", 131072, 131072))
        self.assertEqual(e["base_instructions"], TEMPLATE["base_instructions"])
        self.assertEqual((e["visibility"], e["service_tiers"], e["supported_reasoning_levels"]),
                         ("list", [], []),
                         "listed, so model/list returns it; no tiers or levels it can't honour")
        unknown = codex_launcher.local_model_entry("m", TEMPLATE)["context_window"]
        self.assertEqual(unknown, codex_launcher.LOCAL_CATALOG_FALLBACK_CONTEXT)

    def test_an_unreadable_bundled_catalog_is_none_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(codex_launcher.bundled_catalog(Path(d), codex=Path(d) / "no-codex"))
            fake = Path(d) / "codex"
            fake.write_text("#!/bin/sh\necho not-json\n")
            fake.chmod(0o755)
            self.assertIsNone(codex_launcher.bundled_catalog(Path(d), codex=fake))

    def test_a_quote_in_the_catalog_path_cannot_break_out_of_the_string(self):
        t = codex_launcher.local_config_toml("http://h:1", "m", None, 'a"\nmodel_provider = "x')
        self.assertEqual(sum(1 for line in t.splitlines() if line.startswith("model_provider")), 1)


class TheLocalProviderConfig(unittest.TestCase):
    def test_names_only_the_local_server_and_no_openai_login(self):
        t = codex_launcher.local_config_toml("http://127.0.0.1:1235", "gpt-oss-20b", 131072)
        self.assertIn('base_url = "http://127.0.0.1:1235/v1"', t)
        self.assertIn('model = "gpt-oss-20b"', t)
        self.assertIn('model_provider = "corral_local"', t)
        self.assertIn("requires_openai_auth = false", t)
        self.assertIn("model_context_window = 131072", t)
        self.assertNotIn("openai.com", t)
        self.assertEqual(t.count("base_url"), 1)

    def test_a_quote_in_the_model_id_cannot_break_out_of_the_string(self):
        t = codex_launcher.local_config_toml("http://x", 'a"\nmodel_provider = "openai')
        self.assertIn('model = "a\\"\\u000Amodel_provider = \\"openai"', t)
        # Negative control: exactly one unescaped provider line.
        provider_lines = [ln for ln in t.splitlines() if ln.startswith("model_provider =")]
        self.assertEqual(provider_lines, ['model_provider = "corral_local"'])

    def test_settings_come_from_the_local_lane_env(self):
        cfg = codex_launcher.local_settings(LOCAL_ENV)
        self.assertEqual(cfg, {"url": "http://127.0.0.1:1235", "model": "gpt-oss-20b",
                               "api": "openai"})

    def test_ambient_vendor_keys_never_reach_the_adapter(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x",
                                          "ANTHROPIC_API_KEY": "k"}):
            env = codex_launcher.build_env(Path("/tmp/local-home"))
        self.assertEqual(env["CODEX_HOME"], "/tmp/local-home")
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)


class TheLocalLaneAvailability(unittest.TestCase):
    def reason(self, env, models=("gpt-oss-20b",), server_down=None):
        import ollama_acp
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_launcher, "resolve_adapter", return_value="/bin/true"), \
             mock.patch.object(ollama_acp, "unavailable_reason", return_value=server_down), \
             mock.patch.object(ollama_acp, "list_models", return_value=list(models)):
            return codex_launcher.local_unavailable_reason()

    def test_available_when_the_server_offers_the_model(self):
        self.assertIsNone(self.reason(LOCAL_ENV))

    def test_refused_on_the_ollama_dialect(self):
        r = self.reason(dict(LOCAL_ENV, CORRAL_OLLAMA_API="ollama"))
        self.assertIn("CORRAL_OLLAMA_API=openai", r)

    def test_refused_without_a_model(self):
        self.assertIn("CORRAL_OLLAMA_MODEL", self.reason(dict(LOCAL_ENV, CORRAL_OLLAMA_MODEL="")))

    def test_refused_when_the_server_is_down(self):
        self.assertEqual(self.reason(LOCAL_ENV, server_down="server not reachable"),
                         "server not reachable")

    def test_refused_when_the_model_is_not_loaded(self):
        self.assertIn("not offered", self.reason(LOCAL_ENV, models=("other-model",)))

    def test_main_writes_the_config_then_execs_the_adapter(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict(os.environ, LOCAL_ENV), \
             mock.patch.object(codex_launcher, "LOCAL_CODEX_HOME", Path(d) / "h"), \
             mock.patch.object(codex_launcher, "local_unavailable_reason", return_value=None), \
             mock.patch.object(codex_launcher, "resolve_adapter", return_value="/bin/adapter"), \
             mock.patch.object(codex_launcher, "local_context_window", return_value=None), \
             mock.patch.object(codex_launcher, "bundled_catalog", return_value=None), \
             mock.patch.object(codex_launcher.os, "execve") as ex:
            codex_launcher.main(["--local"])
            written = (Path(d) / "h" / "config.toml").read_text()
        self.assertIn('base_url = "http://127.0.0.1:1235/v1"', written)
        self.assertNotIn("model_catalog_json", written, "no template, no catalog: as before")
        self.assertEqual(ex.call_args[0][2]["CODEX_HOME"], str(Path(d) / "h"))

    def test_main_points_codex_at_a_catalog_naming_the_local_model(self):
        import json
        bundled = {"models": [dict(TEMPLATE, slug="cloud-a")]}
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict(os.environ, LOCAL_ENV), \
             mock.patch.object(codex_launcher, "LOCAL_CODEX_HOME", Path(d) / "h"), \
             mock.patch.object(codex_launcher, "local_unavailable_reason", return_value=None), \
             mock.patch.object(codex_launcher, "resolve_adapter", return_value="/bin/adapter"), \
             mock.patch.object(codex_launcher, "local_context_window", return_value=131072), \
             mock.patch.object(codex_launcher, "bundled_catalog", return_value=bundled), \
             mock.patch.object(codex_launcher.os, "execve"):
            codex_launcher.main(["--local"])
            home = Path(d) / "h"
            written = (home / "config.toml").read_text()
            catalog = json.loads((home / "local-model-catalog.json").read_text())
        self.assertIn(f'model_catalog_json = "{home / "local-model-catalog.json"}"', written)
        self.assertEqual([(m["slug"], m["context_window"]) for m in catalog["models"]],
                         [("gpt-oss-20b", 131072)], "the local model only, never cloud presets")

    def test_main_refuses_with_the_reason_and_execs_nothing(self):
        with mock.patch.object(codex_launcher, "local_unavailable_reason",
                               return_value="server not reachable"), \
             mock.patch.object(codex_launcher.os, "execve") as ex:
            self.assertEqual(codex_launcher.main(["--local"]), 127)
        ex.assert_not_called()


class TheLocalModelMenu(unittest.TestCase):
    def test_lane_is_registered_with_tools(self):
        spec = sessions.AGENTS["codex-local"]
        self.assertTrue(spec["tools"])
        self.assertIn("--local", spec["argv"])
        self.assertIn("codex-local", sessions.AGENT_GROUPS["agents"]["keys"])

    def test_filter_drops_cloud_presets_and_keeps_other_options(self):
        out = sessions.filter_model_options(MODEL_OPTIONS, ["gpt-oss-20b"])
        self.assertEqual([o["value"] for o in out[0]["options"]], ["gpt-oss-20b"])
        self.assertEqual(out[1], MODEL_OPTIONS[1])
        # The input is not mutated.
        self.assertEqual(len(MODEL_OPTIONS[0]["options"]), 3)

    def test_an_empty_allow_list_filters_nothing(self):
        self.assertEqual(sessions.filter_model_options(MODEL_OPTIONS, []), MODEL_OPTIONS)

    def absorbed(self, agent):
        pane = object.__new__(sessions.Pane)
        pane.agent, pane.config = agent, {}
        pane.mgr = mock.Mock()
        with mock.patch.object(sessions, "local_models", return_value=["gpt-oss-20b"]):
            pane._absorb_config(MODEL_OPTIONS)
        return [o["value"] for o in pane.config["model"]["options"]]

    def test_the_local_pane_only_offers_local_models(self):
        self.assertEqual(self.absorbed("codex-local"), ["gpt-oss-20b"])

    def test_the_cloud_codex_pane_keeps_its_catalog(self):
        # Negative control: the filter is the local lane's alone.
        self.assertEqual(self.absorbed("codex"), ["gpt-oss-20b", "gpt-6.1-sol", "gpt-6-astra"])

    def test_the_dialog_catalog_is_cut_to_local_models(self):
        import lane_probe
        with mock.patch.object(lane_probe, "catalog_probe",
                               return_value=(["gpt-6.1-sol", "gpt-oss-20b"], "gpt-6.1-sol")), \
             mock.patch.object(sessions, "local_models", return_value=["gpt-oss-20b"]):
            self.assertEqual(sessions._local_catalog(), (["gpt-oss-20b"], "gpt-oss-20b"))


class TheConsultAliases(unittest.TestCase):
    def test_local_names_the_agent_lane_and_local_chat_the_chat_lane(self):
        self.assertEqual(consult.lane_key("local"), "codex-local")
        self.assertEqual(consult.lane_key("lmstudio"), "codex-local")
        self.assertEqual(consult.lane_key("local-chat"), "ollama")


if __name__ == "__main__":
    unittest.main()
