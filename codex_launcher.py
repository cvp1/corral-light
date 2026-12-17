#!/usr/bin/env python3
"""Corral-owned ChatGPT (Codex) ACP launcher.

Launches @agentclientprotocol/codex-acp over OpenAI's codex app-server, with
a dedicated CODEX_HOME so no ambient ~/.codex config is inherited. Auth stays
in the CLI's own state (`codex login`); no key enters argv, env, or logs.

`--local` runs the same adapter against the host's own OpenAI-compatible model
server (LM Studio, llama.cpp server, vLLM) instead of OpenAI: a separate
CODEX_HOME whose config.toml this launcher writes on every start, naming only
CORRAL_OLLAMA_URL as the provider. No login, nothing leaves the machine, and
the tools and permission rail are Codex's own, so the local model gets the
same approval cards as every other agent lane.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_ADAPTER = HERE / "spike" / "node_modules" / ".bin" / "codex-acp"
# The version-matched codex CLI the adapter bundles, used for login so auth
# state is written by the same codex the lane runs.
BUNDLED_CODEX = HERE / "spike" / "node_modules" / ".bin" / "codex"
CODEX_HOME = Path(os.environ.get(
    "CORRAL_CODEX_HOME", str(Path.home() / ".config/corral-light/codex-home")))
# Optional node install off PATH; ignored when absent.
_NODE_BIN = Path.home() / ".hermes" / "node" / "bin"
NODE_BIN = _NODE_BIN if _NODE_BIN.is_dir() else None

# Workspace-write, network off; escalations become ACP permission requests.
# Override: CORRAL_CODEX_MODE.
DEFAULT_MODE = "agent"

# ── --local: Codex on this host's own model server ────────────────────────
LOCAL_CODEX_HOME = Path(os.environ.get(
    "CORRAL_CODEX_LOCAL_HOME",
    str(Path.home() / ".config/corral-light/codex-local-home")))
LOCAL_PROVIDER_ID = "corral_local"


def local_settings(env=None) -> dict:
    """{"url", "model", "api"} for the local server, from the local lane's env."""
    env = os.environ if env is None else env
    return {"url": (env.get("CORRAL_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/"),
            "model": (env.get("CORRAL_OLLAMA_MODEL") or "").strip(),
            "api": (env.get("CORRAL_OLLAMA_API") or "ollama").strip().lower()}


def _toml_str(v: str) -> str:
    """A TOML basic string: backslash, quote and every control character
    escaped, so no value can end the line and start a key of its own."""
    out = []
    for ch in v:
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def local_config_toml(url: str, model: str, context: int | None = None,
                      catalog: str | None = None) -> str:
    """The whole config.toml for the local home. Written, never merged: an
    edit there cannot point the lane at another provider."""
    lines = [
        "# Written by codex_launcher.py --local on every start; edits are lost.",
        f"model = {_toml_str(model)}",
        f"model_provider = {_toml_str(LOCAL_PROVIDER_ID)}",
    ]
    if context:
        lines.append(f"model_context_window = {int(context)}")
    if catalog:
        lines.append(f"model_catalog_json = {_toml_str(catalog)}")
    lines += [
        "",
        f"[model_providers.{LOCAL_PROVIDER_ID}]",
        'name = "Local model server"',
        f"base_url = {_toml_str(url + '/v1')}",
        'wire_api = "responses"',
        "requires_openai_auth = false",
        "",
    ]
    return "\n".join(lines)


def local_context_window(url: str, model: str, timeout: float = 3) -> int | None:
    """The loaded context length LM Studio reports (/api/v0/models/<id>), or
    None. Without it Codex falls back to a small default and compacts early."""
    import json
    import urllib.parse
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"{url}/api/v0/models/{urllib.parse.quote(model, safe='')}",
                timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        n = d.get("loaded_context_length") or d.get("max_context_length")
        return int(n) if isinstance(n, int) and 2048 <= n <= 10_000_000 else None
    except Exception:
        return None


# Codex knows only its own models. For any other id it prints "Model metadata
# for `<id>` not found. Defaulting to fallback metadata" and guesses. The fix
# is a model catalog (model_catalog_json) naming the local model, built the
# way codex-acp builds one for a gateway's unknown models (modelListCatalog /
# unknownEntry in its dist): Codex's bundled catalog supplies the instructions
# template, the entry itself is neutral (no vendor tiers, no reasoning levels).
LOCAL_CATALOG_FALLBACK_CONTEXT = 272_000     # codex-acp FALLBACK_CONTEXT_WINDOW
CATALOG_READ_TIMEOUT_S = 10


def catalog_template(bundled) -> dict | None:
    """The bundled entry codex-acp uses as the template for an unknown model:
    listed, with base instructions, lowest priority number. None if none."""
    models = bundled.get("models") if isinstance(bundled, dict) else None
    if not isinstance(models, list):
        return None
    listed = [m for m in models if isinstance(m, dict) and m.get("visibility") == "list"
              and isinstance(m.get("base_instructions"), str)]
    if not listed:
        return None
    return min(listed, key=lambda m: m["priority"] if isinstance(m.get("priority"), (int, float))
               else float("inf"))


def local_model_entry(model: str, template: dict, context: int | None = None) -> dict:
    """One catalog entry for the local model (codex-acp's unknownEntry)."""
    window = int(context) if context else LOCAL_CATALOG_FALLBACK_CONTEXT
    return {
        "slug": model, "display_name": model, "description": None,
        "default_reasoning_level": None, "supported_reasoning_levels": [],
        # "list", not codex-acp's "none": codex-acp 2.14 builds the session's
        # model menu from model/list, which leaves out hidden models, and a
        # session with no models fails ("Codex did not return any models").
        "shell_type": "unified_exec", "visibility": "list", "supported_in_api": True,
        "priority": 99, "additional_speed_tiers": [], "service_tiers": [],
        "availability_nux": None, "upgrade": None,
        "base_instructions": template["base_instructions"], "model_messages": None,
        "include_skills_usage_instructions": False,
        "include_plugin_usage_instructions": False,
        "include_apps_usage_instructions": False,
        "default_reasoning_summary": "auto", "support_verbosity": False,
        "default_verbosity": None, "apply_patch_tool_type": None,
        "web_search_tool_type": "text",
        "truncation_policy": {"mode": "bytes", "limit": 10000},
        "supports_image_detail_original": False,
        "context_window": window, "max_context_window": window, "comp_hash": None,
        "effective_context_window_percent": 95, "experimental_supported_tools": [],
        "input_modalities": ["text", "image"], "supports_search_tool": False,
        "supports_experimental_context": False, "use_responses_lite": False,
        "supports_reasoning_effort_updates": False,
        "node_repl_auto_review_required": False, "node_repl_disabled": False,
    }


def bundled_catalog(home: Path, codex: Path = BUNDLED_CODEX,
                    timeout: float = CATALOG_READ_TIMEOUT_S) -> dict | None:
    """Codex's bundled model catalog (`codex debug models --bundled`), read
    under the lane's own CODEX_HOME. None on any failure: the lane then runs
    as before, with Codex's fallback metadata."""
    import json
    import subprocess
    try:
        r = subprocess.run([str(codex), "debug", "models", "--bundled"],
                           env={**os.environ, "CODEX_HOME": str(home)},
                           stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout, check=False)
        if r.returncode != 0:
            return None
        d = json.loads(r.stdout.decode("utf-8", "replace").lstrip("﻿"))
        return d if isinstance(d, dict) and isinstance(d.get("models"), list) else None
    except Exception:
        return None


def write_local_catalog(home: Path, model: str, context: int | None,
                        bundled: dict | None) -> str | None:
    """Write <home>/local-model-catalog.json naming only the local model;
    its path, or None when there is no template to build it from."""
    import json
    template = catalog_template(bundled)
    if template is None:
        return None
    path = home / "local-model-catalog.json"
    path.write_text(json.dumps({"models": [local_model_entry(model, template, context)]}),
                    encoding="utf-8")
    return str(path)


def local_unavailable_reason() -> str | None:
    """Why the local Codex lane cannot open right now, or None if it can."""
    if not resolve_adapter():
        return (f"codex-acp adapter not installed at {DEFAULT_ADAPTER} — "
                f"run `npm install` in {HERE / 'spike'}")
    cfg = local_settings()
    if cfg["api"] != "openai":
        return ("needs an OpenAI-compatible local server: set "
                "CORRAL_OLLAMA_API=openai and CORRAL_OLLAMA_URL (LM Studio, "
                "llama.cpp server)")
    if not cfg["model"]:
        return "set CORRAL_OLLAMA_MODEL to the local model's id"
    import ollama_acp
    reason = ollama_acp.unavailable_reason(timeout=3)
    if reason:
        return reason
    if cfg["model"] not in ollama_acp.list_models():
        return f"model {cfg['model']} is not offered by {cfg['url']}"
    return None


def resolve_adapter(explicit: str | None = None) -> str | None:
    """Return the adapter executable without probing auth or starting it."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    else:
        env = os.environ.get("CORRAL_CODEX_ACP")
        if env:
            candidates.append(Path(env).expanduser())
        candidates.append(DEFAULT_ADAPTER)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def auth_present() -> bool:
    """True if auth.json exists and carries a usable token."""
    from sessions import usable_credential
    return usable_credential(CODEX_HOME / "auth.json")


# ── login facts for the module feed (docs/finops-module-plan.md §4.4) ──────
# From the newest rollout only: session_meta.creator_account_id names the
# account, token_count.rate_limits.plan_type the plan. auth.json is never
# opened here (its existence is a stat).
ROLLOUT_TAIL_BYTES = 256 * 1024
_ENUM_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def _enum(v):
    return v if isinstance(v, str) and 0 < len(v) <= 64 and set(v) <= _ENUM_OK else None


def newest_rollout(home: Path | None = None) -> Path | None:
    """The most recently written rollout under CODEX_HOME/sessions."""
    root = Path(home or CODEX_HOME) / "sessions"
    best, best_m = None, -1.0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                continue
            p = Path(dirpath) / name
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if m > best_m:
                best, best_m = p, m
    return best


def _rollout_account_and_plan(path: Path):
    """(creator_account_id, plan_type) out of one rollout; either may be None.
    Only these two fields are kept from what is parsed."""
    import json
    account = plan = None
    try:
        with path.open("rb") as fh:
            for _ in range(5):                    # session_meta is the header
                line = fh.readline()
                if not line:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("type") == "session_meta":
                    p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
                    a = p.get("creator_account_id")
                    account = a if isinstance(a, str) and a.strip() else None
                    break
            size = path.stat().st_size
            fh.seek(max(0, size - ROLLOUT_TAIL_BYTES))
            tail = fh.read()
    except OSError:
        return account, plan
    for line in reversed(tail.split(b"\n")):
        if b'"token_count"' not in line or b'"plan_type"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        rl = p.get("rate_limits") if isinstance(p, dict) else None
        if isinstance(rl, dict) and _enum(rl.get("plan_type")):
            plan = rl["plan_type"]
            break
    return account, plan


def login_facts(hasher=None, home: Path | None = None) -> dict:
    """{"present", "plan", "fingerprint", "source"}: never a token or raw id."""
    home = Path(home or CODEX_HOME)
    out = {"present": (home / "auth.json").is_file(), "plan": None,
           "fingerprint": None, "source": "rollout"}
    newest = newest_rollout(home)
    if newest is None:
        out["source"] = None
        return out
    account, plan = _rollout_account_and_plan(newest)
    out["plan"] = plan
    if hasher is not None and account:
        out["fingerprint"] = hasher(account)
    return out


def login_command() -> str:
    """The exact shell line to paste, including creating CODEX_HOME (codex
    refuses to start when it does not exist)."""
    codex = BUNDLED_CODEX if BUNDLED_CODEX.is_file() else Path("codex")
    return (f"mkdir -p {CODEX_HOME} && "
            f"CODEX_HOME={CODEX_HOME} {codex} login --device-auth")


# Ambient provider credentials never reach the adapter.
_STRIP_ENV_PREFIXES = ("OPENAI_", "ANTHROPIC_", "GEMINI_", "GOOGLE_", "XAI_", "GROK_")


def build_env(home: Path | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_STRIP_ENV_PREFIXES)}
    env["CODEX_HOME"] = str(home or CODEX_HOME)
    env["NO_BROWSER"] = "1"          # headless host; device-auth, not a browser
    # Explicit, not setdefault: an ambient INITIAL_AGENT_MODE must not win.
    env["INITIAL_AGENT_MODE"] = os.environ.get("CORRAL_CODEX_MODE", DEFAULT_MODE)
    if NODE_BIN and str(NODE_BIN) not in env.get("PATH", ""):
        env["PATH"] = f"{NODE_BIN}:{env.get('PATH', '')}"
    return env


def unavailable_reason() -> str | None:
    """Why this lane cannot open right now, or None if it can."""
    if not resolve_adapter():
        # Name the absolute path actually probed.
        return (f"codex-acp adapter not installed at {DEFAULT_ADAPTER} — "
                f"run `npm install` in {HERE / 'spike'} (or set "
                f"CORRAL_CODEX_ACP)")
    if not auth_present():
        return f"not logged in — run: {login_command()}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch the ChatGPT (Codex) ACP adapter")
    parser.add_argument("--print-argv", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--local", action="store_true",
                        help="run against this host's own model server, not OpenAI")
    args = parser.parse_args(argv)
    reason = local_unavailable_reason() if args.local else unavailable_reason()
    if reason:
        name = "Local agent (Codex)" if args.local else "ChatGPT (Codex)"
        print(f"{name} unavailable: {reason}", file=sys.stderr, flush=True)
        return 127
    adapter = resolve_adapter()
    if args.print_argv:
        print(adapter, flush=True)
        return 0
    home = LOCAL_CODEX_HOME if args.local else CODEX_HOME
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    if args.local:
        cfg = local_settings()
        context = local_context_window(cfg["url"], cfg["model"])
        catalog = write_local_catalog(home, cfg["model"], context, bundled_catalog(home))
        (home / "config.toml").write_text(local_config_toml(
            cfg["url"], cfg["model"], context, catalog), encoding="utf-8")
    os.execve(adapter, [adapter], build_env(home))
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
