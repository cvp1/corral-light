#!/usr/bin/python3
"""sessions — Corral Light's session manager: spawn agents, hold state, persist
events.

Corral stores only what ACP does not: which agent process is live, the ordered
event stream per pane, and pending permission requests. Each pane's permission
posture is set by Corral, never inherited from the host's ambient config.
"""
import contextlib
import hashlib
import functools
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
import re

import acp
import claude_auth
import stops
import ledger
import mcp
import worktrees as _wt
import challenge as _chl
import review_sandbox as _sbx
import module_sandbox as _sbx_mod
import testrunner as _trn
import review_egress as _egress
import module_feed as _feed
import progress_mcp

ROOT = Path(__file__).resolve().parent
# Separate from the full Corral's state dir so two hubs never share panes or keys.
STATE = Path(os.environ.get("CORRAL_LIGHT_STATE",
                            Path.home() / ".local/share/corral-light"))
# Fail closed: a test that imports sessions without a scratch state dir would
# write panes into the operator's live store (2026-11-21: 143 fake panes
# leaked). No production module imports unittest, so this never trips the hub.
if "unittest" in sys.modules and "CORRAL_LIGHT_STATE" not in os.environ:
    raise RuntimeError("sessions imported under a test runner with no "
                       "CORRAL_LIGHT_STATE: call testkit.scratch.default_state() "
                       "before importing sessions or hub")
# Optional node install not on PATH; ignored when absent.
_NODE_BIN = Path(os.environ.get("CORRAL_NODE_BIN",
                                Path.home() / ".hermes" / "node" / "bin"))
NODE_BIN = _NODE_BIN if _NODE_BIN.is_dir() else None
ADAPTER = Path(os.environ.get("CORRAL_CLAUDE_ADAPTER",
                              ROOT / "spike" / "node_modules" / ".bin" / "claude-agent-acp"))

# ── the shared core ───────────────────────────────────────────────────────
# Pane/Manager behaviour shared with the full Corral lives in corral_core;
# bounds are re-exported by name for importers of this module.
from corral_core import sessions as _core                        # noqa: E402

MAX_TEST_ATTEMPTS = 8        # test runs kept per pane, newest first

# Set by the hub to hublink.Service.reopen_refusal: why a pane may not be
# reopened here (it was handed to another hub), or None.
REOPEN_GATE = None

DEFAULT_POSTURE = _core.DEFAULT_POSTURE

TASK_MAX = 20000        # a task is typed, not pasted logs; bounded like a prompt
GOAL_TASK_CHARS, GOAL_DONE_CHARS = 300, 200


# A test is the oracle for "done", so an agent must not quietly rewrite it to
# pass (ImpossibleBench, arXiv 2510.20270: most Claude cheating was editing the
# tests). Under Review at the end, a write to one of these goes to the
# operator's card instead of being allowed automatically, and the review card
# tags it. A name or a directory decides; it errs toward "test" (a card costs
# a click, a missed test costs the oracle). Mirrored in app.js isTestPath.
TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs",
                       "testdata", "fixtures", "testkit"})
_TEST_FILE = re.compile(r"(test_.*\.py|.*_test\.(py|go|rs|rb)|conftest\.py|"
                        r"selftest_.*|.*\.(test|spec)\.[a-z0-9]+)$")


def is_test_path(rel):
    """True when a repo-relative path is a test or test support. Pure."""
    parts = [x.lower() for x in Path(rel).parts]
    if not parts:
        return False
    return any(x in TEST_DIRS for x in parts[:-1]) or bool(_TEST_FILE.match(parts[-1]))


# Said after a task that has a finish line: an agent that finds the task and
# the tests disagree should ask, not "fix" the test (the same paper: a way to
# flag a human cut cheating from 54% to 9% for one model).
ORACLE_NOTE = ("If the task and the tests disagree, or a test looks wrong, stop and "
               "ask me; never edit or delete a test just to make it pass.")


def compose_task(task, done_when=None, preamble=""):
    """The first message New sends: a role's instructions (if any), the task,
    then its finish line. ("", None) when there is no task. Pure."""
    task = (task or "").strip()
    done = " ".join((done_when or "").split())
    if not task:
        return "", None
    if len(task) > TASK_MAX:
        raise ValueError(f"the task is {len(task)} characters; the limit is {TASK_MAX}")
    text = task + (f"\n\nDone when: {done}\n\n{ORACLE_NOTE}" if done else "")
    if preamble:
        text = preamble.rstrip() + "\n\n---\n\n" + text
    flat = " ".join(task.split())
    goal = {"task": flat[:GOAL_TASK_CHARS], "done": done[:GOAL_DONE_CHARS] or None}
    return text, goal
DISPLAY_STATES = _core.DISPLAY_STATES
IDLE_DISPLAY_S = _core.IDLE_DISPLAY_S
display_state = _core.display_state
MAX_EVENTS = _core.MAX_EVENTS
MAX_LOG_BYTES = _core.MAX_LOG_BYTES
MAX_PANES = _core.MAX_PANES
MAX_PENDING_PERMS = _core.MAX_PENDING_PERMS
MAX_PERM_BYTES = _core.MAX_PERM_BYTES
POSTURES = _core.POSTURES
QUOTE_CHARS = _core.QUOTE_CHARS
_now = _core._now

_CATALOG_LOCK = threading.Lock()   # one writer at a time for catalog.json


# Re-exported for importers of the old name.
_QueuedText = _core.QueuedText


class ReplyMoved(Exception):
    """A reply sent from a rail card no longer matches what that card showed:
    the question was answered or replaced, or the agent has taken another
    turn. Refused before anything is recorded; the caller keeps the draft."""

    def __init__(self, current):
        super().__init__("this pane has moved on since that card was drawn: "
                         "read it again, then send")
        self.current = current


class _AnnouncesUnsent:
    """The pane's turn ledger, plus one event: `unsent` {turn, why}.

    Every path that drops a queued message (withdraw, stop, pause, /clear,
    the agent dying, an internal error) closes it `interrupted` with
    was="accepted": it never reached the agent. Announcing it here, at the
    one place they all pass, lets a caller waiting on that turn (`corral-light
    say`) stop waiting instead of hanging on a turn_end that cannot come.
    """

    def __init__(self, inner, pane):
        self._inner, self._pane = inner, pane

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def mark(self, tid, state, why=None, **extra):
        r = self._inner.mark(tid, state, why=why, **extra)
        if tid and state == "interrupted" and extra.get("was") == "accepted":
            try:
                self._pane.emit("unsent", {"turn": tid, "why": str(why or "")[:300]},
                                activity=False)
            except Exception:           # noqa: BLE001 — the ledger never raises
                pass
        return r
TURN_VIAS = _core.TURN_VIAS

# Who answered a permission card, as the client declares it (a label, not a
# control, like TURN_VIAS): the wall, the operator's terminal (`corral-light
# ok|no`), or a script such as lane_matrix. Any other value is recorded as
# unknown, so the transcript never claims "you" for an answer it cannot place.
ANSWER_VIAS = ("wall", "terminal", "script", "hub")


# A reviewer's lane at its most read-only (vendor-enforced, set and read back
# on every start and resume). Claude and Grok get the same from posture
# "strict"; the sandbox is the layer under all of them.
REVIEWER_CONFIG = {"codex": {"mode": "read-only"}, "codex-local": {"mode": "read-only"},
                   "gemini": {"mode": "default"}}


def review_login_refusal(lane, label, min_s):
    """Why a sandboxed reviewer on `lane` must not start now, or None. Its
    sign-in is never renewed inside the sandbox, so it has to last."""
    left = _sbx.login_seconds_left(lane)
    if left is None or left >= min_s:
        return None
    state = (f"{label} is signed out" if left <= 0
             else f"{label}'s sign-in lapses in {int(left // 60)} minutes")
    return (f"{state}. A sandboxed reviewer never renews a "
            f"sign-in (this vendor rotates them, and a renewal it could not save "
            f"would sign you out everywhere). Use {label} in any pane, which renews "
            f"it, then start the challenge again")


def perm_digest(req):
    """(bytes, sha256) of a permission request's displayed body, exactly as the
    core's _on_permission computes them for a card (test: T-SNP-1)."""
    tc = req.get("toolCall") or {}
    body = {"rawInput": tc.get("rawInput"),
            "content": tc.get("content") or [],
            "locations": tc.get("locations") or []}
    try:
        blob = json.dumps(body, sort_keys=True, default=str)
    except (TypeError, ValueError):
        blob = repr(body)
    return len(blob), hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()

MAX_ROSTER = MAX_PANES * 5      # cap on all panes, live or detached

# Each pane's agent runs under a keeper (keeper.py) so a hub restart does not
# end it. CORRAL_LIGHT_KEEPER=0 forks adapters directly, as before.
KEEPER_ENABLED = os.environ.get("CORRAL_LIGHT_KEEPER", "1") != "0"
# AF_UNIX paths are short (104 bytes on macOS): a long state dir falls back
# to a per-user dir under /tmp, 0700.
KEEPER_SOCK_MAX = 100


def _state_lock(pane):
    """The lock for a pane's `dead` write and the adopt path's check-then-set
    (nothing else is taken under it). setdefault is atomic in CPython."""
    return pane.__dict__.setdefault("_state_lock", threading.Lock())


def keeper_sock_path(pane_id, pane_dir, base="/tmp"):
    """Where pane `pane_id`'s keeper listens, or None to run it without one.

    The fallback for a long state dir is a per-user dir in /tmp, which any
    local user could pre-create (or plant as a symlink) to sit in front of
    the socket. It is used only when lstat says it is a real directory,
    owned by us, mode 0700; anything else fails closed to no keeper (the
    pane works, a restart just ends it, as before keepers), said loudly."""
    # A name of its own per keeper: no successor ever shares a path, so no
    # cleanup can remove another keeper's door (and no inode check is needed).
    tag = secrets.token_hex(4)
    p = Path(pane_dir) / "keeper" / f"s-{tag}.sock"
    if len(str(p).encode("utf-8", "replace")) <= KEEPER_SOCK_MAX:
        return p
    import stat as _stat
    d = Path(base) / f"corral-light-{os.getuid()}"
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    except OSError as e:
        print(f"corral-light: no keeper for pane {pane_id}: cannot make {d}: {e}",
              file=sys.stderr, flush=True)
        return None
    try:
        st = os.lstat(d)
    except OSError as e:
        print(f"corral-light: no keeper for pane {pane_id}: {d}: {e}",
              file=sys.stderr, flush=True)
        return None
    if (not _stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or _stat.S_IMODE(st.st_mode) & 0o077):
        print(f"corral-light: no keeper for pane {pane_id}: {d} is not a private "
              f"directory of this user (a symlink, another owner, or open to "
              f"others) -- refusing to put the agent's socket there",
              file=sys.stderr, flush=True)
        return None
    return d / f"k-{pane_id}-{tag}.sock"
MAX_PROMPT = 200_000
QUEUE_PREVIEW = 400            # chars of a queued message shown in Next up
# Pasted images: stored in the pane's folder by hash, sent as ACP image blocks
# only to a lane that says it takes them. 3.75 MB raw stays under the 5 MB
# base64 a frontier API accepts per image.
IMAGE_MAX = 3_750_000
IMAGES_PER_MESSAGE = 4
IMAGES_PER_PANE = 200
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
               "image/webp": ".webp"}
MAX_QUEUED_TURNS = 4           # type-ahead depth per pane; beyond it, say no

# ── own-branch worktrees (docs/worktree-review-plan.md) ──────────────────────
# Lanes that passed the Phase 0 matrix ON THIS PLATFORM: Linux in
# docs/worktree-phase0.md; macOS in docs/worktree-phase0-macos.md (its own run
# on the Mac host: Codex's sandbox there is Seatbelt, a different mechanism, so
# a Linux pass never carries over). Gemini, on its 2026-11-21 lane default
# (mode `default`, `yolo` forbidden): enabled on macOS after its own matrix run
# there (docs/worktree-phase0-macos.md, 2026-11-22); still held on Linux, where
# the matrix ran only under the old `yolo` default and recorded no rail.
# Never host:* (cwd ignored) or ollama (no tools). Override with
# CORRAL_LIGHT_WORKTREE_LANES=a,b; kill switch CORRAL_LIGHT_WORKTREES_ENABLED=0
# refuses new worktree panes (existing ones still resume and can be discarded).
WORKTREE_LANES = {"linux": ("claude", "codex", "grok"),
                  "darwin": ("claude", "codex", "grok", "gemini")}
PLATFORM_NAMES = {"linux": "Linux", "darwin": "macOS"}
WORKTREE_PREAMBLE = (
    "[Corral] You are working in a git worktree on your own branch. Work only "
    "inside this folder. Do not push, rebase, reset, or touch other branches; "
    "the user reviews and publishes.")


def worktree_lanes():
    raw = os.environ.get("CORRAL_LIGHT_WORKTREE_LANES")
    if raw:
        return tuple(x.strip() for x in raw.split(",") if x.strip())
    return WORKTREE_LANES.get(sys.platform, ())


# "Review at the end" only where docs/ux-10x-plan.md section 5.3's lane matrix
# passed on a strict own-branch pane: every in-tree edit reached the hub as a
# request and every shell command raised a card. Codex's agent mode runs both
# without asking (its posture is not mapped). Grok's strict default runs the
# shell commands its own policy allows, writes such as `touch` included, with
# no card. Offering the option there would promise what it cannot do.
# Override with CORRAL_LIGHT_REVIEW_AT_END_LANES=a,b.
REVIEW_AT_END_LANES = ("claude",)
# ...and only on the posture the matrix passed on. Under `auto` Grok runs with
# --always-approve and Claude's classifier approves shell commands itself, so
# "shell commands still ask" would be false. While it is on, the lane's own
# mode may only be one of these (Claude's `default` and `plan` both ask).
REVIEW_AT_END_POSTURE = "strict"
REVIEW_AT_END_MODES = ("default", "plan")


def review_at_end_lanes():
    raw = os.environ.get("CORRAL_LIGHT_REVIEW_AT_END_LANES")
    if raw:
        return tuple(x.strip() for x in raw.split(",") if x.strip())
    return REVIEW_AT_END_LANES


def review_at_end_refusal(agent):
    """Why `agent` cannot use "Review at the end", or None. The own-branch
    refusal comes first: without an own branch there is nothing to review."""
    why = worktree_refusal(agent)
    if why:
        return why
    if agent not in review_at_end_lanes():
        return (f"Review at the end is not enabled for the {agent} lane: it runs "
                f"some shell commands without asking, so they would never reach "
                f"a card")
    return None


def worktree_refusal(agent):
    """Why `agent` cannot start on its own branch here, or None."""
    if os.environ.get("CORRAL_LIGHT_WORKTREES_ENABLED", "1") == "0":
        return "own branches are switched off (CORRAL_LIGHT_WORKTREES_ENABLED=0)"
    import features
    if not features.is_on("worktrees"):
        return "own branches are switched off (Features dialog, features-off.json)"
    if agent.startswith("host:"):
        return "remote lanes ignore the folder, so they cannot use an own branch"
    if agent == "ollama":
        return "the local lane has no tools, so an own branch would do nothing"
    if agent not in worktree_lanes() and not os.environ.get("CORRAL_LIGHT_WORKTREE_LANES") \
            and agent in WORKTREE_LANES["linux"]:
        where = PLATFORM_NAMES.get(sys.platform, sys.platform)
        return (f"own branches are not enabled for the {agent} lane on {where} yet: its "
                f"lane matrix has not run there (docs/worktree-plan-macos.md)")
    if agent not in worktree_lanes():
        return f"own branches are not enabled for the {agent} lane yet"
    return None


def inside_worktree_root(path):
    root = os.path.realpath(_wt.worktree_root())
    p = os.path.realpath(path)
    return p == root or p.startswith(root + os.sep)

STALL_S = 300                  # busy with nothing emitted for this long = suspect
PARKED_PREVIEW_CHARS = 120     # chars of each parked message quoted in a note

# Config a pane inherits from ~/.claude by symlink (stays current, unlike a copy).
LINKED_CONFIG = ("skills", "agents", "commands", "plugins", "prompts", "CLAUDE.md")

# settings.json keys a pane does not inherit: permissions (the pane's posture
# owns it), hooks (auto-run code), statusLine (no ACP surface).
SETTINGS_DROPPED = ("permissions", "hooks", "statusLine")


# Corral postures mapped to the agent's ACP `mode` values, set live via
# session/set_config_option (no config dir, so no macOS Keychain issue).
# A posture with no entry is left unset and reported, never guessed.
POSTURE_MODE = {
    "strict": "default",       # prompt on dangerous operations
    "edits":  "acceptEdits",   # auto-accept edits, prompt the rest
    "auto":   "auto",          # a classifier decides; still escalates
}

GROK_LAUNCHER = ROOT / "grok_launcher.py"
OLLAMA_ACP = ROOT / "ollama_acp.py"
NATIVE_ANTIGRAVITY_LAUNCHER = ROOT / "antigravity_acp_launcher.py"
# Same override the launcher reads (antigravity_acp_launcher.BINARY): the
# container image installs the server under /opt, not under home.
NATIVE_ANTIGRAVITY_BIN = Path(os.environ.get(
    "CORRAL_ANTIGRAVITY_ACP_BINARY",
    str(Path.home() / ".local/lib/corral/antigravity-acp/agy_acp_server.par")))
NATIVE_ANTIGRAVITY_HELPER = NATIVE_ANTIGRAVITY_BIN.with_name("localharness_external")


# --- Catalog probes: a lane's model list WITHOUT starting a pane ------------
# Seeds the new-pane dialog's model list from the lane's own catalog;
# a pane's real session/new still overwrites it.
def _local_catalog():
    """(values, default) for the local agent lane: the probe's model list cut
    to what the local server offers. None when nothing is left."""
    r = __import__("lane_probe").catalog_probe("codex-local")
    if not r:
        return None
    allowed = set(local_models())
    values = [v for v in r[0] if v in allowed]
    if not values:
        return None
    return (values, r[1] if r[1] in values else values[0])


def _probe_ollama():
    """(values, default) for the local Ollama lane, or None. Never raises."""
    try:
        import ollama_acp
        tags = ollama_acp.list_models()
        return (tags, tags[0]) if tags else None
    except Exception as e:  # noqa: BLE001 — a probe is a nicety, never a blocker
        print(f"corral-light: ollama catalog probe skipped: {e}",
              file=sys.stderr, flush=True)
        return None


AGENTS = {
    "claude": {
        "label": "Claude Code",
        "argv": [str(ADAPTER)],
        "requires": (str(ADAPTER),),
        "posture_via_config_dir": True,
        # Preferred over the config dir: the mode is acked on the wire.
        "posture_via_acp_mode": True,
        "tools": True,
        # A live handshake: checks the lane works and reads its model/effort lists.
        "catalog_probe": lambda: __import__("lane_probe").catalog_probe("claude"),
        "probe_config": lambda a: __import__("lane_probe").full_config(a),
        "live_probe": True,
        # Detects a lapsed login, which session/new alone cannot see.
        "auth_status": lambda: __import__("claude_auth").status(),
    },
    "codex": {
        # ChatGPT via codex-acp; the launcher uses a dedicated CODEX_HOME and keeps
        # auth inside the CLI's own state.
        "label": "ChatGPT (Codex)",
        "argv": [sys.executable, str(ROOT / "codex_launcher.py")],
        "posture_via_config_dir": False,
        "tools": True,
        "needs": "needs ChatGPT login (device-auth) — see codex_launcher.py",
        # The model list is OpenAI's server catalog: probe it, so a new release
        # (gpt-6.2-*, 2026-11-18) reaches the dialog without a pane opening first.
        "catalog_probe": lambda: __import__("lane_probe").catalog_probe("codex"),
        "probe_config": lambda a: __import__("lane_probe").full_config(a),
    },
    "codex-local": {
        # Codex's agent (tools, sandbox, permission cards) on this host's own
        # OpenAI-compatible model server: the fallback when no vendor lane is
        # live. No login; the launcher writes a provider config naming only
        # CORRAL_OLLAMA_URL, so the prompt never leaves the machine.
        "label": "Local agent (Codex on the local model)",
        "argv": [sys.executable, str(ROOT / "codex_launcher.py"), "--local"],
        "requires": (str(ROOT / "codex_launcher.py"),),
        "posture_via_config_dir": False,
        "tools": True,
        "needs": ("needs an OpenAI-compatible local server (LM Studio) — "
                  "CORRAL_OLLAMA_API=openai, CORRAL_OLLAMA_URL, CORRAL_OLLAMA_MODEL"),
        # Only the local server's models in the picker, never OpenAI's presets.
        "models_only": lambda: local_models(),
        "catalog_probe": lambda: _local_catalog(),
        "probe_config": lambda a: __import__("lane_probe").full_config(a),
    },
    "grok": {
        # Grok CLI's own ACP stdio mode; the CLI owns auth.
        "label": "Grok",
        "argv": [sys.executable, str(GROK_LAUNCHER)],
        "requires": (str(GROK_LAUNCHER),),
        "posture_via_config_dir": False,
        # No ACP mode option and no --permission-mode on `grok agent`: the
        # posture is realized by argv at spawn (CORRAL_POSTURE -> launcher).
        # Postures absent here (edits) are reported as not enforced.
        "posture_via_argv": __import__("grok_launcher").POSTURE_REALIZED,
        "tools": True,
        "needs": "needs Grok CLI authentication",
        # Grok CLI 1.0.89 advertises its models over ACP (older CLIs sent null,
        # which froze the dialog on a display-only model with no picker).
        "catalog_probe": lambda: __import__("lane_probe").catalog_probe("grok"),
        "probe_config": lambda a: __import__("lane_probe").full_config(a),
    },
    "gemini": {
        # Native antigravity-acp server. Do not seed the catalog from `agy models`:
        # it can list ids the server rejects. Install/verify via install_antigravity_acp.py.
        "label": "Antigravity (Gemini)",
        "argv": [sys.executable, str(NATIVE_ANTIGRAVITY_LAUNCHER)],
        # The lane's own approval mode, applied at session/new; the vendor enforces it.
        # 2026-11-21: was "yolo" (no permission request, so no card, whatever the
        # posture). Now "default", confirmed from the vendor's reply on every
        # attachment; "yolo" is forbidden (refused at start, resume and set_config).
        "default_config": {"mode": "default"},
        "forbidden_modes": ("yolo",),
        # The pane's posture, as Antigravity's own modes (2026-11-23). Gemini has
        # no "auto" (a classifier) mode, so POSTURE_MODE's "auto" was never
        # offered: every posture fell back to the lane default and the pane
        # reported postureEnforced: false. auto_edit is its nearest: edits
        # auto-approved, every shell command still asks (a card). strict stays
        # "default". Applied after the lane default and read back from the reply;
        # a reviewer's mode (REVIEWER_CONFIG) and a pane's explicit mode are
        # applied after this and win.
        "posture_via_acp_mode": True,
        "posture_modes": {"strict": "default", "edits": "auto_edit", "auto": "auto_edit"},
        # No keeper: a kept agent is picked back up without re-checking its mode,
        # so a hub restart ends a Gemini agent and resume re-verifies it.
        "keeper": False,
        # Model: the Pro tier at High effort, not the vendor's default — the operator
        # 2026-10-03, for panels. Pinned by INTENT, not by id: Antigravity renames
        # ids (gemini-pro-agent vanished ~2026-10-16 and every pane fell back to
        # gemini-4-argon-medium for two weeks). Each session resolves the intent
        # against what the server offers (resolve_model_intent); if no Pro-class
        # model is offered at all, the pane refuses to start rather than run a
        # weaker tier. A pane's own explicit model choice always wins.
        # 2026-11-21: Neon (gemini-4-neon-*) added; the operator made it the lane
        # default on trial, to see if Gemini earns its panel seat back. Argon
        # stays offered and is the intent's fallback if Neon is withdrawn.
        "model_intent": {"prefer": "gemini-4-neon-high",
                         "exclude": ("flash", "lite", "nano"),
                         "effort_rank": ("high", "medium", "low"),
                         "says": "Gemini Pro-class at the highest effort offered"},
        "requires": (str(NATIVE_ANTIGRAVITY_LAUNCHER),
                     str(NATIVE_ANTIGRAVITY_BIN),
                     str(NATIVE_ANTIGRAVITY_HELPER)),
        "posture_via_config_dir": False,
        "tools": True,
        "needs": "official Google native ACP — authenticated by Antigravity OAuth",
    },
    "ollama": {
        # Local Ollama over ACP: chat only, no tools, no permission rail.
        "label": ("Local (OpenAI-compatible) — chat only"
                  if os.environ.get("CORRAL_OLLAMA_API", "").strip().lower() == "openai"
                  else "Local (Ollama) — chat only"),
        "argv": ["/usr/bin/env", "python3", str(OLLAMA_ACP)],
        "requires": (str(OLLAMA_ACP),),
        "posture_via_config_dir": False,
        # No filesystem access: attached notes must be quoted inline.
        "tools": False,
        # No mcpServers support: can receive peer messages but not send them.
        "mcp": False,
        "needs": ("answers from the local "
                  + ("OpenAI-compatible server"
                     if os.environ.get("CORRAL_OLLAMA_API", "").strip().lower() == "openai"
                     else "Ollama")
                  + " — no key, works offline; "
                  "chat only, no tools and no permission rail"),
        "catalog_probe": lambda: _probe_ollama(),
    },
}


# --- Host shell lanes: one SSH SHELL pane per configured host ---------------
# Hosts come from a hand-written JSON file, not ~/.ssh/config (which lists
# non-shell hosts). ssh_acp.py runs exactly what the user types: no LLM, no
# permission rail. Never hand this lane to an agent as a tool.
SSH_ADAPTER = ROOT / "ssh_acp.py"
# [{"name", "ip", "user", "key"}] (`ip` may be an ssh_config alias), or
# [{"name", "connect": "<command whose stdin is a bash>"}] for a local test lane.
EXTRA_SSH_HOSTS = Path(os.environ.get(
    "CORRAL_LIGHT_SSH_HOSTS",
    str(Path.home() / ".config/corral-light/ssh-hosts.json")))
MAX_SSH_HOSTS = 8


def _live_ssh_hosts():
    hosts = []
    try:
        if EXTRA_SSH_HOSTS.is_file():
            for h in json.loads(EXTRA_SSH_HOSTS.read_text())[:MAX_SSH_HOSTS]:
                if not h.get("name"):
                    continue
                entry = {"name": h["name"], "tier": h.get("tier", ""),
                         "argv": [sys.executable, str(SSH_ADAPTER),
                                  "--name", h["name"]],
                         "needs": "shell over ssh — runs what you type, as you"}
                if h.get("connect"):
                    entry["env"] = {"SSH_ACP_CONNECT": h["connect"]}
                else:
                    entry["argv"] += ["--ip", h.get("ip", "")]
                    if h.get("key"):
                        entry["argv"] += ["--key", h["key"]]
                    if h.get("user"):
                        entry["argv"] += ["--user", h["user"]]
                    entry["needs"] = (f"shell over ssh to {h.get('ip', '?')} — "
                                      f"runs what you type, as you")
                hosts.append(entry)
    except Exception as e:  # noqa: BLE001 — a malformed file must not break the picker
        print(f"corral-light: {EXTRA_SSH_HOSTS} unreadable: {e}",
              file=sys.stderr, flush=True)
    return hosts


def refresh_host_lanes():
    """(Re)build one `host:<name>` shell lane per configured host.

    Removed hosts are tombstoned, not dropped, so existing transcripts still render.
    """
    current = {}
    for h in _live_ssh_hosts():
        key = f"host:{h['name']}"
        tier = f" ({h['tier']})" if h.get("tier") else ""
        spec = {"label": f"SSH — {h['name']}{tier}",
                "argv": h["argv"],
                "requires": (str(SSH_ADAPTER),),
                "posture_via_config_dir": False,
                # No tools, so no permission rail.
                "tools": False,
                "needs": h.get("needs", "")}
        if h.get("env"):
            spec["env"] = h["env"]
        current[key] = spec
    for key, spec in AGENTS.items():
        if isinstance(key, str) and key.startswith("host:") and key not in current:
            spec["unavailable"] = (f"no longer listed in {EXTRA_SSH_HOSTS.name} "
                                   "— the transcript remains readable")
    AGENTS.update(current)


refresh_host_lanes()


MAX_CWD_SUGGESTIONS = 24


def default_cwd():
    """Default cwd for a new conversation: CORRAL_WORKSPACE if set and present,
    else ~/aios if present, else home."""
    ws = workspace()
    if ws is not None:
        return ws
    aios = Path.home() / "aios"
    return aios if aios.is_dir() else Path.home()


def workspace():
    """CORRAL_WORKSPACE as an existing directory, else None."""
    raw = os.environ.get("CORRAL_WORKSPACE")
    if not raw:
        return None
    p = Path(raw).expanduser()
    return p if p.is_dir() else None


def cwd_suggestions(recent=()):
    """Existing directories to suggest as a cwd, best first.

    Open panes' dirs, then checkouts, then common containers under home; bounded.
    """
    out, seen = [], set()

    def add(path):
        try:
            p = Path(path).expanduser()
            s = str(p)
        except (OSError, ValueError):
            return
        if s in seen or not p.is_dir():
            return
        seen.add(s)
        out.append(s)

    for c in recent:                       # panes already open here
        add(c)
    home = Path.home()
    ws = workspace()
    if ws is not None:
        add(ws)                            # the declared workspace (CORRAL_WORKSPACE)
    add(home / "aios")                     # AIOS workspace, if Seed is installed
    add(home)
    containers = []
    for name in ("Github", "github", "Projects", "projects", "src", "code",
                 "dev", "Developer", "Documents", "repos", "work", "notes"):
        d = home / name
        if d.is_dir():
            containers.append(d)
    for d in containers:
        add(d)
    # One level inside each container, checkouts first; not recursive.
    for d in containers:
        try:
            children = sorted(x for x in d.iterdir()
                              if x.is_dir() and not x.name.startswith("."))
        except OSError:
            continue
        for x in children:
            if (x / ".git").exists():
                add(x)
        for x in children:
            add(x)
        if len(out) >= MAX_CWD_SUGGESTIONS:
            break
    return out[:MAX_CWD_SUGGESTIONS]




def seed_config_dir(d, posture):
    """A config dir Corral owns, carrying THIS pane's posture.

    Links capability dirs from ~/.claude and copies ~/.claude.json (needed for
    model entitlements). Returns None if no usable credential can be carried.
    """
    d = Path(d)
    real = Path.home() / ".claude"
    if darwin_keychain_blocks_isolation():
        return None            # platform fact, not a credential-content one
    d.mkdir(parents=True, exist_ok=True)
    # Owner-only: the dir carries a credential. Applied on every call.
    try:
        d.chmod(0o700)
    except OSError:
        pass
    # Without a usable credential a private dir cannot authenticate; return None
    # so the caller falls back to the user's own config.
    cred_dst = d / ".credentials.json"
    cred_src = real / ".credentials.json"
    # Link, not copy: a copy goes stale when another holder refreshes the token.
    # A metadata-only stub (Keychain-backed account) authenticates nothing.
    if usable_credential(cred_src):
        if not _core.link_shared_credential(cred_src, cred_dst) and not (
                cred_dst.is_symlink() or cred_dst.is_file()):
            return None
    elif not (cred_dst.is_symlink() or cred_dst.is_file()):
        return None                 # nothing usable, and nothing to fall back on
    # else: keep an existing link through a transient bad read of the source.
    src = Path.home() / ".claude.json"
    if src.is_file() and not (d / src.name).is_file():
        try:
            shutil.copy2(src, d / src.name)
            (d / src.name).chmod(0o600)
        except OSError:
            pass          # a missing seed costs models, never correctness
    for name in LINKED_CONFIG:
        src, dst = real / name, d / name
        if not src.exists():
            continue
        try:
            if dst.is_symlink():
                if dst.readlink() == src:
                    continue
                dst.unlink()
            elif dst.exists():
                continue                  # something real is there; leave it
            dst.symlink_to(src)
        except OSError:
            pass          # a missing link costs a capability, never safety

    try:
        base = json.loads((real / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        base = {}
    merged = {k: v for k, v in base.items() if k not in SETTINGS_DROPPED}
    # Keep the host's deny rules, drop its allow rules (a host allow would bypass
    # a strict posture), then overlay defaultMode from POSTURES.
    host_perm = base.get("permissions") or {}
    perm = {"allow": [], "deny": list(host_perm.get("deny") or [])}
    perm.update(POSTURES[posture])
    merged["permissions"] = perm
    (d / "settings.json").write_text(json.dumps(merged, indent=1), encoding="utf-8")
    return d


def project_key(cwd):
    """Claude Code's directory name for a project under <config>/projects:
    the absolute path with every character that is not a letter or digit
    replaced by '-' (/srv/work/aios -> -srv-work-aios)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def link_project_memory(config_dir, cwd):
    """Point a pane's auto-memory for `cwd` at the user's shared store.

    Claude Code keeps a project's auto-memory in <CLAUDE_CONFIG_DIR>/projects/
    <key>/memory. A pane's private config dir (seed_config_dir) therefore gave
    every pane a memory of its own: notes a pane saved reached no other session,
    the pane read only its own MEMORY.md at start, and writes there bypassed a
    workspace's guard on the shared store, which resolves real paths
    (2026-10-16). Only the memory dir is linked: the rest of projects/<key>
    holds this pane's own session transcripts.

    Returns "linked", "ok" (already linked), "kept" (a real dir with notes is
    left alone: merge them into the shared store, then remove it) or None.
    """
    if config_dir is None or not cwd:
        return None
    key = project_key(cwd)
    shared = Path.home() / ".claude" / "projects" / key / "memory"
    mine = Path(config_dir) / "projects" / key / "memory"
    try:
        shared.mkdir(parents=True, exist_ok=True)
        mine.parent.mkdir(parents=True, exist_ok=True)
        if mine.is_symlink():
            if mine.readlink() == shared:
                return "ok"
            mine.unlink()
        elif mine.is_dir():
            notes = [p for p in mine.iterdir()
                     if not (p.name == "MEMORY.md" and p.is_file()
                             and not p.read_text(encoding="utf-8", errors="replace").strip())]
            if notes:
                print(f"corral-light: {mine} holds {len(notes)} note(s) of its own; "
                      f"left in place (merge them into {shared}, then remove it)",
                      file=sys.stderr, flush=True)
                return "kept"
            for p in mine.iterdir():          # only an empty MEMORY.md
                p.unlink()
            mine.rmdir()
        elif mine.exists():
            return "kept"                     # a file where the dir goes: not ours
        mine.symlink_to(shared)
        return "linked"
    except OSError as e:
        print(f"corral-light: pane memory not linked to {shared}: {e}",
              file=sys.stderr, flush=True)
        return None          # a missing link costs shared memory, never the pane


# Ambient vendor credentials never reach a pane; the strip list lives in
# corral_core. Opt-out: CORRAL_LIGHT_ALLOW_VENDOR_ENV=1.
STRIP_ENV_PREFIXES = _core.STRIP_ENV_PREFIXES
vendor_env_present = _core.vendor_env_present
strip_prefixes = _core.strip_prefixes


def spawn_env(spec, config_dir=None, posture=None):
    """The environment one agent process launches under (start and resume)."""
    env = {}
    if NODE_BIN:
        env["PATH"] = f"{NODE_BIN}:{os.environ.get('PATH', '')}"
    env.update(spec.get("env") or {})
    # None: no private dir is possible, so the agent uses ~/.claude and the pane
    # reports postureEnforced: false.
    if spec["posture_via_config_dir"] and config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        # The CLI saves credentials by rename, which replaces the pane's link
        # with a private file: the first pane to refresh then strands every
        # other holder on a rotated token. Name the one real store instead;
        # the CLI also takes its refresh lock there, so panes take turns.
        env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = str(Path.home() / ".claude")
    # Argv lanes (grok) read the posture in their launcher and turn it into
    # the vendor's own flag; other lanes never see it.
    if spec.get("posture_via_argv") and posture:
        env["CORRAL_POSTURE"] = posture
    return env


def darwin_keychain_blocks_isolation():
    """True when per-pane CLAUDE_CONFIG_DIR isolation cannot work on this platform.

    On macOS, setting CLAUDE_CONFIG_DIR suffixes the Keychain service name the
    SDK looks up, so the existing login is not found.
    """
    return sys.platform == "darwin"


def usable_credential(path):
    """Does this credentials file carry a non-empty access/refresh token?

    Searches any nesting depth; never returns or logs the value.
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    def has_token(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if (k in ("accessToken", "refreshToken", "access_token",
                          "refresh_token")
                        and isinstance(v, str) and v.strip()):
                    return True
                if has_token(v):
                    return True
        elif isinstance(o, list):
            return any(has_token(x) for x in o)
        return False

    return has_token(doc)


# Lanes that sign in to their own vendor, not to Claude.
OWN_LOGIN_LANES = ("codex", "grok", "gemini")


def lane_auth_remedy(agent, reason):
    """The dead reason for a non-Claude lane that failed on its own login.

    Names the lane and its own login command; the vendor's error stays in
    brackets. Never the Claude remedy: that sends the operator to the wrong
    vendor's sign-in."""
    label = (AGENTS.get(agent) or {}).get("label", agent)
    cmd = None
    try:
        if agent == "grok":
            from grok_launcher import login_command, resolve_grok
            cmd = login_command(resolve_grok())
        elif agent == "codex":
            from codex_launcher import login_command
            cmd = login_command()
    except Exception:                              # noqa: BLE001 — wording only
        cmd = None
    how = f" (or run `{cmd}` on the hub machine, then Resume)" if cmd else ""
    return (f"{label} is not signed in — click Sign in{how}. The pane resumes by "
            f"itself after a sign-in from here. "
            f"[{str(reason)[:160]}]")


def posture_enforceable(spec, posture=None):
    """Can Corral impose a posture on this lane on this host?

    With `posture`, whether THAT posture can be imposed (an argv lane realizes
    only the postures its launcher maps); without, whether any can.
    """
    # ACP mode needs no config dir; the live pane reports what it actually got.
    if spec.get("posture_via_acp_mode"):
        return True
    via_argv = spec.get("posture_via_argv")
    if via_argv:
        return posture is None or posture in via_argv
    if not spec.get("posture_via_config_dir"):
        return False
    if darwin_keychain_blocks_isolation():
        return False
    return usable_credential(Path.home() / ".claude" / ".credentials.json")


def _skill_commands(agent):
    """Local skill/command catalog for `/` completion before the agent advertises its own."""
    out = {}
    roots = (Path.home() / ".claude" / "skills", Path.home() / ".claude" / "commands")
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.glob("*/SKILL.md") if root.name == "skills" else root.glob("*.md"):
            try:
                text = path.read_text(encoding="utf-8")[:5000]
            except (OSError, UnicodeError):
                continue
            name = path.parent.name if root.name == "skills" else path.stem
            match = re.search(r"^description:\s*(.+)$", text, re.M)
            description = (match.group(1).strip().strip('"\'') if match else "")[:160]
            out[name] = {"name": name, "description": description,
                         "status": "native" if agent == "claude" else "prompt-only"}
    # Corral's own, so every backend discovers it the same way.
    out["mcp"] = {"name": "mcp", "description": "Show or reconnect MCP servers",
                  "status": "native"}
    return sorted(out.values(), key=lambda item: item["name"])


# --- Picker grouping --------------------------------------------------------
# Picker families. A lane joins by explicit `keys` (wins) or key `prefix`.
# Order is display order; `agents` stays first so its first live lane is preselected.
AGENT_GROUPS = {
    "agents": {
        "label": "Agents",
        "keys": ("claude", "codex", "grok", "gemini", "codex-local", "ollama"),
        "hint": "one conversation, one process, one transcript",
    },
    "ssh": {
        "label": "SSH — remote shell",
        "prefix": "host:",
        "hint": "one persistent shell on the host; runs exactly what you type, "
                "with no agent and no permission rail",
    },
}
def _rig_role(role_id, agent, posture):
    """A rig seat's `role`, resolved by this product's roles.py."""
    import roles                                        # noqa: WPS433
    from corral_core import rigs as _rigs
    return _rigs.resolve_with(roles, role_id, agent, posture)


# Configure the core at import, before any pane exists.
_core.configure(AGENTS=AGENTS, AGENT_GROUPS=AGENT_GROUPS, STATE=STATE,
                ALLOW_VENDOR_ENV_VAR="CORRAL_LIGHT_ALLOW_VENDOR_ENV",
                ROLE_RESOLVER=_rig_role, ROSTER_CAP=MAX_ROSTER)

# Derived from STATE, so it is only correct after configure().
CATALOG = _core.CATALOG
_group_of = _core._group_of
agent_groups = _core.agent_groups






LANES_OFF = Path(os.environ.get("CORRAL_LIGHT_CONFIG_DIR",
                                Path.home() / ".config/corral-light")) / "lanes-off.json"


def apply_lanes_off(path=None):
    """Lanes the operator switched off: {"off": {"<lane>": "why"}} in
    ~/.config/corral-light/lanes-off.json. Each named lane is marked
    unavailable (the picker, consult, panels and create all refuse it, and a
    panel never picks it to synthesize); a lane taken off the list comes back.
    Read on every call, so editing the file needs no restart. An unreadable
    file switches nothing off and says so in the log (the lanes stay as they
    are: this file only ever removes a lane, never adds one).
    2026-11-07: the operator took gemini out after Antigravity offered only Flash."""
    path = Path(path or LANES_OFF)
    off = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data.get("off") if isinstance(data, dict) else None
        if isinstance(raw, dict):
            off = {str(k): str(v or "") for k, v in raw.items()}
        elif isinstance(raw, list):
            off = {str(k): "" for k in raw}
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(f"corral-light: lanes-off: {path} unreadable ({type(e).__name__}); no lane switched off by it",
              file=sys.stderr, flush=True)
    for key, spec in AGENTS.items():
        if key in off:
            spec["unavailable"] = "switched off by the operator" + (f": {off[key]}" if off[key] else "") \
                + f" ({path.name})"
            spec["_off"] = True
        elif spec.pop("_off", False):
            spec.pop("unavailable", None)
    return off


def available_agents():
    """The picker's lane list: only what can actually run on this host."""
    # Re-read the host file on every render so new hosts appear without a restart.
    refresh_host_lanes()
    apply_lanes_off()
    out = []
    # Reported on every lane so the operator sees it when choosing.
    stripped = vendor_env_present()
    for key, spec in AGENTS.items():
        if spec.get("_off"):
            out.append({"key": key, "label": spec["label"], "available": False,
                        "why": spec["unavailable"], "postureEnforced": False,
                        "tools": bool(spec.get("tools"))})
            continue
        exe = Path(spec["argv"][0])
        # `requires` covers files beyond argv[0] (e.g. the script an interpreter runs).
        missing = [p for p in spec.get("requires", ()) if not Path(p).exists()]
        # grok: the launcher checks binary and auth; argv[0] alone cannot.
        if key == "grok":
            from grok_launcher import unavailable_reason
            reason = unavailable_reason()
            out.append({"key": key, "label": spec["label"],
                        "available": reason is None, "why": reason or "",
                        "signIn": (reason or "").startswith("not logged in"),
                        # Same answer a live pane gives (argv lanes realize a posture).
                        "postureEnforced": posture_enforceable(spec),
                        "tools": bool(spec.get("tools"))})
            continue
        # codex: adapter present AND logged in, resolved by its launcher.
        if key == "codex":
            from codex_launcher import unavailable_reason
            reason = unavailable_reason()
            out.append({"key": key, "label": spec["label"],
                        "available": reason is None, "why": reason or "",
                        "signIn": (reason or "").startswith("not logged in"),
                        # Same answer a live pane gives (argv lanes realize a posture).
                        "postureEnforced": posture_enforceable(spec),
                        "tools": bool(spec.get("tools"))})
            continue
        # codex-local: adapter present AND the local server offers the model.
        if key == "codex-local":
            from codex_launcher import local_unavailable_reason
            reason = local_unavailable_reason()
            out.append({"key": key, "label": spec["label"],
                        "available": reason is None, "why": reason or "",
                        "postureEnforced": posture_enforceable(spec),
                        "tools": bool(spec.get("tools"))})
            continue
        # ollama needs a running server, not just the adapter on disk.
        if key == "ollama":
            reason = f"not installed: {missing[0]}" if missing else None
            if reason is None:
                import ollama_acp
                reason = ollama_acp.unavailable_reason(timeout=AVAIL_OLLAMA_TIMEOUT_S)
            out.append({"key": key, "label": spec["label"],
                        "available": reason is None,
                        "why": reason or spec.get("needs", ""),
                        "postureEnforced": bool(spec["posture_via_config_dir"]),
                        "tools": bool(spec.get("tools"))})
            continue
        # Antigravity is a pinned Linux x86-64 binary: check the platform before files,
        # then the sign-in method (the server handshakes without one but refuses session/new).
        if key == "gemini":
            from install_antigravity_acp import auth_problem, platform_problem
            problem = platform_problem() or (None if missing else auth_problem())
            if problem:
                out.append({"key": key, "label": spec["label"],
                            "available": False,
                            "why": problem.split("\n")[0],
                            "postureEnforced": False,
                            "tools": bool(spec.get("tools"))})
                continue
        # live_probe lanes are judged by a real (cached) handshake, which also fills
        # the model/effort pickers.
        if spec.get("live_probe") and not missing:
            import lane_probe
            r = lane_probe.probe(key)
            ok, why = bool(r["ok"]), r["error"] or spec.get("needs", "")
            # A lapsed login passes the handshake but fails at the first prompt; the
            # credential's expiry overrides.
            auth = spec.get("auth_status")
            sign_in = False
            if ok and auth:
                a = auth() or {}
                if a.get("ok") is False:
                    ok, why = False, a.get("why") or why
                    sign_in = True     # the picker offers Sign in
                elif a.get("why"):
                    why = a["why"]
            out.append({"key": key, "label": spec["label"],
                        "available": ok, "why": why, "signIn": sign_in,
                        "postureEnforced": posture_enforceable(spec),
                        "tools": bool(spec.get("tools"))})
            continue
        if spec.get("unavailable"):
            ok, why = False, spec["unavailable"]
        elif not exe.exists():
            ok, why = False, f"not installed: {exe}"
        elif missing:
            ok, why = False, f"not installed: {missing[0]}"
        else:
            ok, why = True, spec.get("needs", "")
        out.append({"key": key, "label": spec["label"], "available": ok, "why": why,
                    # Asks the host, not just the lane, whether a posture can be set.
                    "postureEnforced": posture_enforceable(spec),
                    "tools": bool(spec.get("tools"))})
    if stripped:
        note = _core.vendor_env_note(stripped)
        for item in out:
            item["envNote"] = note
    # A missing adapter this host can put back (repair.py): the picker's Fix it.
    import repair
    for item in out:
        if not item["available"] and item["key"] in repair.LANES and \
                not AGENTS[item["key"]].get("_off") and repair.missing(item["key"]):
            item["repair"] = True
    # Group every lane in one pass after all appends.
    for item in out:
        gid = _group_of(item["key"])
        if gid:
            item["group"] = gid
            item["memberLabel"] = (item["key"].split(":", 1)[1]
                                   if ":" in item["key"] else item["label"])
    return out


# ── lane availability, off the request path (docs/PERF-REVIEW-2026-10-04.md) ──
# available_agents() costs 30 to 70 ms (the Ollama HTTP probe, launcher checks)
# and on a cold cache a full lane_probe handshake or a `security` call. Run on
# every /api/state, that was most of a state request's latency. One bounded
# worker computes it; requests serve its last result.
# No timer: the worker used to recompute every 5 s whether or not anyone was
# looking — ~17k Ollama /api/tags hits a day per host, flooding ollama.log
# (2026-10-12). Now it runs at boot, on invalidate(), and when a read finds the
# result older than AVAIL_PERIOD_S. An idle hub probes nothing.
# Not the observer tick: that tick runs auth_sweep resumes and is the wedge
# detector, so a slow probe there would delay both.
AVAIL_PERIOD_S = 60             # staleness that lets a read trigger a recheck
AVAIL_OLLAMA_TIMEOUT_S = 1      # the probe's own default is 5 s; the worker waits less


def tool_event(data):
    """The `tool` event for an ACP tool_call / tool_call_update. Beside what the
    transcript row shows, it keeps the tool's name, the Agent call a subagent's
    call belongs to, and — for the Agent and flow progress tools only — a
    bounded copy of the input (progress_mcp.kept_input), which the wall's
    progress strip and agents panel are drawn from."""
    cc = (data.get("_meta") or {}).get("claudeCode") or {}
    ev = {"id": data.get("toolCallId"), "title": data.get("title"),
          "kind": data.get("kind"), "status": data.get("status"),
          "content": (data.get("content") or [])[:6],
          "locations": (data.get("locations") or [])[:8]}
    name = data.get("name") or cc.get("toolName")
    if isinstance(name, str) and name:
        ev["name"] = name[:120]
    parent = cc.get("parentToolUseId")
    if isinstance(parent, str) and parent:
        ev["parent"] = parent[:120]
    kept = progress_mcp.kept_input(ev.get("name"), data.get("rawInput"))
    if kept:
        ev["input"] = kept
    return ev


class Availability:
    """Last known lanes + Claude login status, refreshed by one daemon thread
    on demand — never on a timer.

    Without start() (tests, one-shot tools) every read computes fresh, which
    is exactly the old behaviour. A probe that hangs stalls only the worker:
    readers keep getting the previous result, stamped with when it was taken."""

    def __init__(self, period=AVAIL_PERIOD_S):
        self.period = period
        self._lock = threading.Lock()          # guards the published result
        self._compute = threading.Lock()       # one computation at a time
        self._wake = threading.Event()
        self._thread = None
        self.agents = None
        self.auth = None
        self.checked_at = 0.0
        self.errors = 0

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="lane-availability",
                                            daemon=True)
            self._thread.start()

    def _loop(self):
        while True:
            self.refresh()
            self._wake.wait()          # sleeps until invalidate() or a stale read
            self._wake.clear()

    def refresh(self, only_if_empty=False):
        with self._compute:
            if only_if_empty and self.agents is not None:
                return                 # the worker's pass finished while we waited
            try:
                agents = available_agents()
            except Exception:                        # noqa: BLE001
                self.errors += 1
                return
            try:
                auth = claude_auth.status()
            except Exception:                        # noqa: BLE001
                self.errors += 1
                auth = None
            with self._lock:
                self.agents, self.auth, self.checked_at = agents, auth, time.time()

    def invalidate(self):
        """Recheck now (a spawn failed, a login changed); readers are not blocked."""
        self._wake.set()

    def read(self):
        """(agents, claude_auth, checked_at)."""
        if self._thread is None:
            return available_agents(), claude_auth.status(), time.time()
        with self._lock:
            if self.agents is not None:
                if time.time() - self.checked_at > self.period:
                    self._wake.set()           # stale: recheck in the background
                return self.agents, self.auth, self.checked_at
        self.refresh(only_if_empty=True)           # first read after boot only
        with self._lock:
            if self.agents is None:                # the first computation failed
                return [], None, 0.0
            return self.agents, self.auth, self.checked_at


AVAIL = Availability()



def _version_key(model_id):
    """Numeric parts of an id, for preferring the newest family (4 > 3.8)."""
    return tuple(int(n) for n in re.findall(r"\d+", model_id))


def local_models():
    """Model ids the local server offers, plus the configured one. Codex lists
    OpenAI's cloud presets beside the local model; picking one on the local
    lane would only fail, so the lane shows these alone."""
    out = []
    try:
        import ollama_acp
        out = list(ollama_acp.list_models())
    except Exception:                           # noqa: BLE001 — never a blocker
        pass
    want = (os.environ.get("CORRAL_OLLAMA_MODEL") or "").strip()
    if want and want not in out:
        out.insert(0, want)
    return out


def filter_model_options(config_options, allowed):
    """configOptions with the model choice cut to `allowed` (ACP shape, raw)."""
    allowed = set(allowed or ())
    if not allowed:
        return config_options
    out = []
    for co in config_options:
        if isinstance(co, dict) and co.get("id") == "model":
            co = dict(co, options=[o for o in (co.get("options") or [])
                                   if isinstance(o, dict) and o.get("value") in allowed])
        out.append(co)
    return out


def resolve_model_intent(offered, intent):
    """Pick the offered model id that best satisfies a lane's model intent, or None.

    The preferred id wins when offered. Otherwise drop excluded families (flash,
    lite...), keep only ids ending in a ranked effort, and take the highest effort,
    then the newest version. None means nothing offered meets the intent.
    """
    offered = list(offered or [])
    if intent.get("prefer") in offered:
        return intent["prefer"]
    ranks = list(intent.get("effort_rank") or ())
    excl = tuple(intent.get("exclude") or ())
    best = None
    for mid in offered:
        low = mid.lower()
        if any(word in low for word in excl):
            continue
        effort = next((e for e in ranks if low.endswith("-" + e)), None)
        if effort is None:
            continue
        key = (-ranks.index(effort), _version_key(mid))
        if best is None or key > best[0]:
            best = (key, mid)
    return best[1] if best else None

class Pane(_core.PaneBase):
    """One conversation: an agent process + its event history."""

    def _absorb_config(self, options):
        # A lane with `models_only` (the local agent) keeps the model choice to
        # what it can actually run; set_config then refuses anything else.
        only = (AGENTS.get(self.agent) or {}).get("models_only")
        if only:
            options = filter_model_options(options, only())
        return super()._absorb_config(options)

    # worktree_id: the registry entry (worktrees.py) this pane owns, or None.
    # review_at_end: in-tree edits are allowed once by the hub and the grant moves
    # to the review (docs/ux-10x-plan.md Part B). reviewed_digest: the summary
    # digest the operator last opened in review, so the blocking card clears
    # on every device at once.
    # challenges: the blind challenges of this pane's branch (Part C), newest
    # first. challenge_of: on a reviewer pane, the author pane it reviews.
    # review_tree: on a reviewer pane, the frozen read-only tree it reviews
    # (its cwd); review_sandboxed: it runs in the reviewer sandbox, and must
    # never start again without it.
    META_KEYS = _core.PaneBase.META_KEYS + ("worktree_id", "review_at_end", "reviewed_digest",
                                            "challenges", "challenge_of", "review_tree",
                                            "review_sandboxed", "title_named",
                                            # tests: test-run attempts on this
                                            # pane's review card (testrunner.py),
                                            # newest first; logs live beside meta.
                                            "tests",
                                            # {sock, dir, pid}: the keeper that holds
                                            # this pane's agent across a hub restart
                                            # (keeper.py). None = the hub forked it.
                                            "keeper")
    worktree_id = None
    keeper = None
    review_at_end = False
    reviewed_digest = None
    challenges = ()
    tests = ()
    challenge_of = None
    review_tree = None
    review_sandboxed = False
    # True only once the operator typed a name. title_locked is not enough:
    # a port locks the title it copied, which may be the first prompt. The
    # module feed publishes a title only when this is set.
    title_named = False

    def rename(self, title):
        self.title_named = True           # before the base saves meta
        return super().rename(title)

    def _init_runtime(self):
        """Initialise every non-persisted field; shared by all construction paths."""
        self.budget_usd = None           # a drafted fix's limit (drafts.py)
        self.error = None
        self.dead_cause = None            # "auth" when the login killed it
        self.dead_login = None            # the login (refresh expiry) it died under
        self.dead_sign_in = None          # the lane whose own login killed it
        self.dead_stop = None             # why it stopped, and what to do (stops.py)
        self.events = []
        self.pending = {}                 # requestId -> the permission payload
        self.client = None
        self.usage = {}
        # Vendor quota windows seen by this pane: {window: observation}
        # (module_feed.quota_windows); merged per window, never computed.
        self.quota = {}
        self.config = {}          # {id: {value, label, options}} straight from ACP
        # Local skills until the agent advertises its own commands.
        self.commands = _skill_commands(getattr(self, "agent", "claude"))
        self.model = None
        self.effort = None
        # What Corral actually imposed; starts as the lane-level claim and is
        # replaced by _apply_posture's result.
        self.posture_enforced = posture_enforceable(
            AGENTS.get(getattr(self, "agent", "claude"), {}))
        self._seq = 0             # monotonic for the life of the pane
        self._queue = []          # type-ahead; drained strictly in order
        self._turn_running = False
        self._in_flight = None    # the prompt _drain popped and is running now
        self._turn_lock = threading.Lock()
        # Bumped whenever self.client is replaced; a _drain thread whose generation
        # has moved on must touch nothing shared.
        self._generation = 0
        self._expect_exit = False  # we are the ones killing it; not a fault
        self._since_rotate_check = 0
        self._replaying = False
        self._log = None
        self.last_activity = time.time()
        self._lock = threading.Lock()
        self._text_lock = threading.Lock()   # coalesced streamed text (core)
        self._text_acc, self._text_timer, self._text_last = "", None, 0.0
        # Own-branch worktrees: review actions hold the send queue (D11).
        self.held = False
        self._action_lock = threading.Lock()
        self.worktree_summary = None
        self.worktree_blocked = None      # why resume is refused (missing/tampered/trashed)
        self._preamble_due = False        # D15: the first prompt carries the preamble



    @classmethod
    def from_meta(cls, meta, mgr):
        """Rebuild a pane from disk in `detached` state, without starting an agent."""
        p = cls.__new__(cls)
        p.id = meta["id"]
        p.agent = meta.get("agent") or "claude"   # null in old metas = claude
        if p.agent not in AGENTS:
            # Lane gone from this build: register a dead stub so snapshot() can't KeyError.
            AGENTS[p.agent] = {
                "label": p.agent, "argv": ["/nonexistent"],
                "posture_via_config_dir": False,
                "unavailable": "this lane no longer exists on this host — "
                               "the transcript remains readable"}
        p.cwd = meta.get("cwd", str(Path.home()))
        p.posture = meta.get("posture", DEFAULT_POSTURE)
        p.mgr = mgr
        p.title_locked = bool(meta.get("title_locked"))
        p.title_named = bool(meta.get("title_named"))
        stored_title = meta.get("title")
        # Migrate an un-renamed non-Claude title equal to the bare cwd name (an old
        # default-title collision).
        stale_collision = (stored_title and not p.title_locked and
                          p.agent != "claude" and stored_title == Path(p.cwd).name)
        p.title = (None if stale_collision else stored_title) or \
            Pane._default_title(p.agent, p.cwd)
        p.minimized = bool(meta.get("minimized"))
        p.background = bool(meta.get("background")) and p.minimized
        p.order = meta.get("order")
        p.pinned = bool(meta.get("pinned"))
        p.created = meta.get("created", _now())
        p.acp_session = meta.get("acp_session")
        p.want_model = meta.get("want_model")
        p.want_effort = meta.get("want_effort")
        # Unused by Light, but restored so save_meta() does not erase it.
        p.ported_from = meta.get("ported_from")
        p.goal = meta.get("goal")
        # Restored so a Corral seat resumed here stays reapable.
        p.ephemeral = bool(meta.get("ephemeral"))
        # None = unaddressable.
        p.seat = meta.get("seat")
        # The spawn its agent (under a keeper) is still running: its pane
        # token derives from this, so the seat and panel tools keep working
        # across a hub restart.
        p.spawn_nonce = meta.get("spawn_nonce") or None
        p.question = _core.PaneBase.restore_question(meta)   # ask_human
        d = meta.get("driven_by")
        p.driven_by = d if isinstance(d, dict) and d.get("hub") and d.get("gen") else None
        p.seat_withheld = False
        # Restored so the next save does not blank them.
        p.role = meta.get("role")
        p.role_sha = meta.get("role_sha")
        p.role_delivery = meta.get("role_delivery")
        p.worktree_id = meta.get("worktree_id")
        # Never loosens on restore: a lane that lost the option keeps its cards.
        p.review_at_end = bool(meta.get("review_at_end")) and bool(p.worktree_id) \
            and review_at_end_refusal(p.agent) is None \
            and p.posture == REVIEW_AT_END_POSTURE
        p.reviewed_digest = meta.get("reviewed_digest")
        p.challenge_of = meta.get("challenge_of")
        p.review_tree = meta.get("review_tree")
        p.review_sandboxed = bool(meta.get("review_sandboxed"))
        p.challenges = []
        for c in (meta.get("challenges") or [])[:_chl.MAX_CHALLENGES]:
            if not isinstance(c, dict):
                continue
            if c.get("state") == "running":     # its watcher died with the old hub
                c = dict(c, state="failed",
                         error="the hub restarted while the reviewer worked; its pane "
                               "may still hold the answer")
            p.challenges.append(c)
        p.tests = []
        for t in (meta.get("tests") or [])[:MAX_TEST_ATTEMPTS]:
            if not isinstance(t, dict):
                continue
            if t.get("state") in _trn.ACTIVE:   # D9: its run died with the old hub
                t = dict(t, state="error", error="the hub restarted during this run")
            p.tests.append(t)
        # No process of its own yet. The keeper record stays: restore() tries
        # to pick its agent back up before anything is reaped.
        p.pid = p.pgid = p.pid_start = None
        k = meta.get("keeper")
        p.keeper = k if isinstance(k, dict) and k.get("sock") and k.get("pid") else None
        p._init_runtime()
        p.state = "detached"
        p.dir = STATE / "panes" / p.id
        p.dir.mkdir(parents=True, exist_ok=True)
        p.events = p._read_events()
        # Resume the seq counter past what is on disk, or the browser would drop new
        # events as duplicates.
        p._seq = max((e.get("seq", 0) for e in p.events), default=0)
        p._rotate_log()
        p._log = (p.dir / "events.jsonl").open("a", encoding="utf-8")
        return p






    # A `dead` pane is resumable too (closed panes leave the roster). Resume
    # closes the old client and parks, never drains, any stale type-ahead.
    RESUMABLE = ("detached", "dead")

    def _park_stale_queue(self):
        """Drop a dead attachment's type-ahead and name every message dropped.

        Never re-sent to the new process; quoted in a `note` so nothing disappears.
        """
        with self._turn_lock:
            parked, self._queue = list(self._queue), []
            self._turn_running = False
            self._generation += 1        # retire any drain still holding the old client
        for t in parked:
            self._turns().mark(getattr(t, "turn", None), "interrupted",
                               why="the agent stopped before it was sent",
                               was="accepted")
        if parked:
            names = "; ".join(repr(t[:PARKED_PREVIEW_CHARS] +
                                   ("…" if len(t) > PARKED_PREVIEW_CHARS else ""))
                              for t in parked)
            self.emit("note", {"text": f"{len(parked)} queued message(s) were "
                                       f"not sent when the agent stopped, and "
                                       f"will not be sent now: {names}",
                               "parked": parked})
        return parked

    def _report_parked(self, parked, live):
        """Name, in the ledger and a note, what a review action's hold parked.

        `live`: the agent is alive and idle, so its attachment was left as it
        is (its events and permission cards keep arriving). A parked message
        from another pane tells its sender at once, not at its wait's timeout."""
        for t in parked:
            if getattr(t, "peer", False):
                self.emit("peer_result", {"turn": getattr(t, "turn", None), "delivered": False,
                                          "reason": "parked: a review action held the pane"},
                          activity=False)
        if not live:
            for t in parked:
                self._turns().mark(getattr(t, "turn", None), "interrupted",
                                   why="the agent stopped before it was sent",
                                   was="accepted")
            names = "; ".join(repr(t[:PARKED_PREVIEW_CHARS] +
                                   ("…" if len(t) > PARKED_PREVIEW_CHARS else ""))
                              for t in parked)
            self.emit("note", {"text": f"{len(parked)} queued message(s) were "
                                       f"not sent when the agent stopped, and "
                                       f"will not be sent now: {names}",
                               "parked": parked})
            return
        for t in parked:
            self._turns().mark(getattr(t, "turn", None), "interrupted",
                               why="a review action failed while it waited",
                               was="accepted")
        if parked:
            names = "; ".join(repr(t[:PARKED_PREVIEW_CHARS] +
                                   ("…" if len(t) > PARKED_PREVIEW_CHARS else ""))
                              for t in parked)
            self.emit("note", {"text": f"{len(parked)} message(s) typed during the review "
                                       f"action were not sent because it failed: {names}",
                               "parked": parked})
        return parked

    def _no_review_action(self):
        """Hold this pane's action lock while an agent is attached (resume, /clear),
        so a review action and a new agent never interleave: Discard cannot
        move the folder under an agent that is starting, and an agent cannot
        start while Discard runs. Refuses at once if an action holds it."""
        if not self.worktree_id:
            return contextlib.nullcontext()
        if not self._action_lock.acquire(blocking=False):
            raise ValueError("a review action is running on this pane; "
                             "try again when it finishes")
        lock = self._action_lock

        @contextlib.contextmanager
        def held():
            try:
                yield
            finally:
                lock.release()
        return held()

    def resume(self):
        """Attach a fresh agent process to this pane's conversation (from detached or dead)."""
        with self._no_review_action():
            return self._resume()

    def _resume(self):
        if self.state not in self.RESUMABLE:
            raise ValueError(f"pane is {self.state}, not detached or dead")
        if self.worktree_id:
            # A review action holds the pane: Discard may be moving its folder,
            # and a resumed agent would keep writing into the trash.
            if self.held:
                raise ValueError("a review action is running on this pane; "
                                 "try again when it finishes")
            # Read the entry as it is now: the CLI restores or resolves it from
            # another process, so a reason cached at discard may be stale.
            self.worktree_blocked = self.mgr._worktree_blocked_reason(self.mgr.worktree_entry(self))
            if self.worktree_blocked:
                raise ValueError(self.worktree_blocked)
        if not self.acp_session and self.worktree_id:
            # D14: a worktree pane whose first start failed retries, in place.
            self.mgr._reserve_live(self)
            if self._log is None:
                self._log = (self.dir / "events.jsonl").open("a", encoding="utf-8")
            self.error = None
            self._preamble_due = True
            self.start()
            return self
        if not self.acp_session:
            raise ValueError("this pane has no agent session to resume")
        prior = self.state
        if prior == "dead":
            # Close the crashed client first so its late agent_exit can't hit the new
            # attachment, and its process group is reaped.
            self._expect_exit = True
            self._reap_failed_client()
            self._park_stale_queue()
        self.mgr._reserve_live(self)
        try:
            if self._log is None:      # pause() closed it; reopen for this attachment
                self._log = (self.dir / "events.jsonl").open("a", encoding="utf-8")
            spec = AGENTS[self.agent]
            env = spawn_env(spec, self._config_dir(), self.posture)
            env["CORRAL_PANE_ID"] = self.id      # tools can tell which pane they run in
            self._expect_exit = False        # a NEW process; its exit is real news
            with self._turn_lock:
                self._generation += 1        # a new attachment; retire any stale drain
                gen = self._generation
            self.error = None
            self.dead_cause = self.dead_login = self.dead_sign_in = self.dead_stop = None
            argv, env, strip = self._launch(spec, env)
            self.client = acp.AcpClient(argv, self.cwd, env=env, strip_env=strip,
                                        keeper=self._keeper_spec(), **self._bind(gen))
            self._record_pid()
            self._note_caps(self.client.initialize())
            # The agent replays the whole transcript on load. We already have
            # it; emitting it again would double the conversation on screen.
            self._replaying = True
            try:
                r = self.client.load_session(self.acp_session, self.cwd,
                                              self._mcp_servers())
            finally:
                self._replaying = False
            # A lane's load notice arrives in `_meta`, since in-band chunks are
            # suppressed with the replay.
            notice = (((r or {}).get("_meta") or {}).get("corral/notice"))
            if isinstance(notice, str) and notice.strip():
                self.emit("note", {"text": notice.strip()[:500],
                                   "contextLost": bool(((r or {}).get("_meta") or {})
                                                       .get("corral/contextLost"))})
            self._absorb_config((r or {}).get("configOptions") or [])
            # session/load returns the agent's defaults; re-impose posture, model, effort.
            self._apply_wants()
            self._apply_reviewer_modes()     # a reviewer's read-only mode, every time
            self.state = "ready"
            self.emit("resumed", {"model": self.model, "effort": self.effort,
                                  "config": self.config,
                                  "postureEnforced": self.posture_enforced,
                                  "from": prior})
        except acp.AgentError as e:
            self._reap_failed_client()      # same leak as start(); see there
            self._dead(f"could not resume: {e}")
        except Exception:
            # Release the `starting` reservation; a dead pane returns to dead.
            if self.state == "starting":
                self.state = prior
            raise
        self.save_meta()
        return self




    def _turns(self):
        """This pane's turn ledger, created lazily (only panes with a dir keep one)."""
        lg = getattr(self, "_ledger", None)
        if lg is None:
            d = getattr(self, "dir", None)
            lg = ledger.TurnLedger(d / "turns.jsonl") if d else ledger.NullLedger()
            lg = _AnnouncesUnsent(lg, self)
            self._ledger = lg
        return lg

    def _close_open_turns(self, why):
        """Mark the in-flight turn and every queued one `interrupted`."""
        with self._turn_lock:
            items = ([getattr(self, "_in_flight", None)]
                     + list(getattr(self, "_queue", [])))
        lg = self._turns()
        for i, t in enumerate(x for x in items if x is not None):
            lg.mark(getattr(t, "turn", None), "interrupted", why=why,
                    was="dispatched" if (i == 0 and items[0] is not None)
                    else "accepted")

    def pause(self):
        self._close_open_turns("paused")
        return super().pause()

    # ── Next up: the type-ahead queue, visible and withdrawable ─────────
    # ── pasted images ────────────────────────────────────────────────────
    def _note_caps(self, info):
        """What the agent said it takes in a prompt (ACP promptCapabilities)."""
        caps = ((info or {}).get("agentCapabilities") or {}).get("promptCapabilities") or {}
        self._prompt_caps = caps if isinstance(caps, dict) else {}

    def accepts_images(self):
        return bool((getattr(self, "_prompt_caps", None) or {}).get("image"))

    def _images_dir(self):
        d = getattr(self, "dir", None)
        return Path(d) / "images" if d else None

    def save_image(self, data, ctype):
        """Store one pasted image; returns its sha256. Refuses what is not the
        type it claims (by its first bytes), too big, or past the pane's cap."""
        ext = IMAGE_TYPES.get(str(ctype or "").split(";")[0].strip().lower())
        if not ext:
            raise ValueError("only PNG, JPEG, GIF or WebP images can be pasted")
        if not data:
            raise ValueError("empty image")
        if len(data) > IMAGE_MAX:
            raise ValueError(f"image is {len(data) // 1_000_000} MB; the limit is "
                             f"{IMAGE_MAX / 1_000_000:.2f} MB")
        sniff = {".png": data[:8] == b"\x89PNG\r\n\x1a\n", ".jpg": data[:3] == b"\xff\xd8\xff",
                 ".gif": data[:4] == b"GIF8",
                 ".webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP"}[ext]
        if not sniff:
            raise ValueError("that file is not the image type it says it is")
        d = self._images_dir()
        if d is None:
            raise ValueError("this pane keeps no files, so it cannot take an image")
        d.mkdir(parents=True, exist_ok=True)
        import hashlib
        sha = hashlib.sha256(data).hexdigest()
        f = d / (sha + ext)
        if not f.exists():
            if len(list(d.iterdir())) >= IMAGES_PER_PANE:
                raise ValueError(f"this pane already holds {IMAGES_PER_PANE} images")
            tmp = d / (sha + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, f)
        return sha

    def image_path(self, sha):
        """The stored file for a sha (64 hex), or None."""
        if not (isinstance(sha, str) and len(sha) == 64
                and all(c in "0123456789abcdef" for c in sha)):
            return None
        d = self._images_dir()
        if d is None:
            return None
        for ext in IMAGE_TYPES.values():
            f = d / (sha + ext)
            if f.is_file():
                return f
        return None

    def _image_type(self, sha):
        f = self.image_path(sha)
        rev = {v: k for k, v in IMAGE_TYPES.items()}
        return rev.get(f.suffix) if f else None

    def _image_blocks(self, shas):
        import base64
        out = []
        for sha in shas or ():
            f = self.image_path(sha)
            if f is not None:
                out.append({"mimeType": self._image_type(sha),
                            "data": base64.b64encode(f.read_bytes()).decode("ascii")})
        return out

    def reply_target(self):
        """What a reply from a rail card would be answering right now, as a
        token the card carries back: `q:<question id>` (or its `at`, for one asked before ids) for an open question,
        `t:<seq>` for a turn that ended on the operator with nothing written
        since, else None. The wall draws its cards from the same events, so
        the token it holds matches this one until the pane moves on."""
        q = getattr(self, "question", None)
        if q and q.get("text"):
            return f"q:{q.get('id') or q.get('at')}"
        if self.state != "ready":
            return None
        with self._lock:
            evs = list(self.events)
        for ev in reversed(evs):
            k = ev.get("kind")
            if k in ("user", "peer"):
                return None
            if k == "turn_end":
                return f"t:{ev.get('seq')}"
        return None

    def _check_reply(self, expect):
        cur = self.reply_target()
        if not expect or str(expect) != cur:
            raise ReplyMoved(cur)

    def queued_view(self):
        """What waits behind the running turn, in run order: [{turn, text, peer}].
        `text` is what was typed (capped at QUEUE_PREVIEW); a peer message is
        listed but cannot be withdrawn here."""
        out = []
        # A pane built without __init__ (tests, a half-restored record) has no
        # queue: that is an empty list, never an error in the snapshot.
        for it in list(getattr(self, "_queue", None) or []):
            shown = getattr(it, "shown", None) or str(it)
            out.append({"turn": getattr(it, "turn", None),
                        "peer": bool(getattr(it, "peer", False)),
                        "text": shown[:QUEUE_PREVIEW]})
        return out

    def _queue_changed(self):
        """Tell browsers the Next up list changed. Callers hold `_turn_lock`, so
        these events are in the same order as the queue edits."""
        self.emit("queue", {"items": self.queued_view()}, activity=False)

    def withdraw(self, turn):
        """Take back a typed-ahead message before it starts; returns its text
        (so Edit can put it back in the composer).

        Under `_turn_lock`, the same lock the drain pops under, so a message
        is either withdrawn or run, never both. Raises LookupError when it
        already started (or is gone), ValueError for a peer's message."""
        with self._turn_lock:
            for i, it in enumerate(self._queue):
                if turn and getattr(it, "turn", None) == turn:
                    break
            else:
                raise LookupError("that message already started or is no "
                                  "longer queued")
            if getattr(it, "peer", False):
                raise ValueError("a message from another pane cannot be "
                                 "withdrawn here")
            self._queue.pop(i)
            text = getattr(it, "shown", None) or str(it)
            self.emit("withdrawn", {"turn": turn}, activity=False)
            self._queue_changed()
        self._turns().mark(turn, "interrupted", why="withdrawn before it was sent",
                           was="accepted")
        return text

    def cancel(self):
        """The Stop button (and Esc): stop the running turn AND what is
        queued behind it.

        The base cancel only interrupted the turn in flight, so anything typed
        ahead ran the moment the cancel landed: pressing stop on a pane with
        three queued messages started the next one. Stop means stop. The
        dropped turns are closed `interrupted` in the ledger and named in the
        transcript; nothing is re-sent. Returns True when there was anything
        to stop.
        """
        with self._turn_lock:
            dropped, self._queue = list(self._queue), []
            if dropped:
                self._queue_changed()
        lg = self._turns()
        for t in dropped:
            lg.mark(getattr(t, "turn", None), "interrupted",
                    why="stopped before it was sent", was="accepted")
        ok = super().cancel()
        if dropped:
            self.emit("note", {"text": f"stopped — {len(dropped)} queued "
                                       f"message(s) were not sent"})
        return bool(ok or dropped)

    def clear_context(self, via=None):
        """/clear: the same pane, a brand-new conversation, on every lane.

        It used to forward the literal text and trust the agent. Only the
        Claude SDK special-cases `/clear`; Codex, Grok, Antigravity and Ollama
        got it as an ordinary prompt and remembered everything. Even on
        Claude the reset was half-real: the SDK moved to a new conversation
        id but this pane kept the OLD acp_session, so the next pause, resume
        or hub restart ran session/load on the pre-clear conversation and
        quietly brought it all back.

        So Corral owns it. Stop whatever is running, end the agent process,
        and start a fresh one with session/new: start(), the exact path every
        new pane takes, so model, effort and posture are re-imposed by
        _apply_wants() and no lane needs a special case. The pane id, title,
        seat and on-disk transcript are kept; the `cleared` marker folds the
        old turns out of view without deleting a byte (PRINCIPLES 18).
        Returns the turn id of the /clear itself.
        """
        with self._no_review_action():
            if self.worktree_id:
                self._refuse_blocked_worktree()
            return self._clear_context(via)

    def _clear_context(self, via=None):
        if self.state == "starting":
            raise ValueError("this pane is still starting — try /clear again "
                             "in a moment")
        if self._log is None:      # paused: pause() closed it; emit() needs it
            self._log = (self.dir / "events.jsonl").open("a", encoding="utf-8")
        lg = self._turns()
        try:
            tid = lg.accept("/clear")
        except OSError as e:
            raise ValueError(f"could not record this turn durably, so it "
                             f"was not accepted: {e}")
        tid = tid or _core.new_turn_id()
        user = {"text": "/clear", "turn": tid}
        if via:
            user["via"] = via
        self.emit("user", user)
        self._note_turn(via)
        # Everything in flight or queued belonged to the old conversation.
        self._close_open_turns("cleared by /clear")
        self._clear_pending("cleared")
        with self._turn_lock:
            self._queue = []
            self._drop_held_peers_locked("cleared")
            self._turn_running = False
            self._in_flight = None
            # Retire any drain still blocked in the OLD client's prompt(): its
            # captured generation goes stale and it will touch nothing.
            self._generation += 1
        old, self.client = self.client, None
        self._expect_exit = True        # the old process's exit is not news
        if old is not None:
            try:
                old.close()
            except Exception:           # noqa: BLE001 — it is going away anyway
                pass
        self.pid = self.pgid = self.pid_start = None
        self.keeper = None
        self.acp_session = None
        self.usage = {}
        self.error = None
        self.dead_cause = self.dead_login = self.dead_sign_in = self.dead_stop = None
        self.emit("cleared", {})
        # The cap still applies: a paused pane coming back is a new live one.
        self.mgr._reserve_live(self)
        self.state = "starting"
        self.start()                    # marks the pane dead itself on failure
        if self.state == "dead":
            lg.mark(tid, "interrupted", why=f"could not start a fresh "
                                            f"session: {self.error}",
                    was="accepted")
        else:
            lg.mark(tid, "completed", stopReason="cleared")
            self.emit("turn_end", {"stopReason": "cleared", "usage": self.usage,
                                   "quota": getattr(self, "quota", None) or {},
                                   "turn": tid, "queued": 0})
        self.save_meta()
        return tid

    def stop(self):
        self._close_open_turns("closed")
        return super().stop()

    def shutdown_note(self, why):
        """Write one note naming the in-flight and queued prompts a hub exit cuts off.

        Changes nothing else. Returns the note text, or None if nothing was pending.
        """
        with self._turn_lock:
            running = getattr(self, "_in_flight", None)
            queued = list(getattr(self, "_queue", []))
        if running is None and not queued:
            return None

        def show(t):
            return repr(t[:PARKED_PREVIEW_CHARS] +
                        ("…" if len(t) > PARKED_PREVIEW_CHARS else ""))
        if self._durable():
            # The keeper holds the agent: the running turn goes on and the
            # next hub adopts it. Only what was still queued here is lost.
            lg = self._turns()
            for t in queued:
                lg.mark(getattr(t, "turn", None), "interrupted",
                        why=f"hub shutdown ({why}): queued, never sent", was="accepted")
            parts = [f"the hub is restarting ({why})"]
            if running is not None:
                parts.append(f"this turn continues under its keeper: {show(running)}")
            if queued:
                parts.append(f"{len(queued)} queued message(s) were not sent: "
                             + "; ".join(show(t) for t in queued))
            text = " — ".join(parts)
            self.emit("note", {"text": text, "shutdown": True, "durable": True,
                               "continues": running, "queued": queued})
            return text

        parts = [f"the hub is shutting down ({why})"]
        if running is not None:
            parts.append(f"this turn was interrupted: {show(running)}")
        if queued:
            parts.append(f"{len(queued)} queued message(s) were not sent: "
                         + "; ".join(show(t) for t in queued))
        parts.append("nothing will be re-sent automatically")
        text = " — ".join(parts)
        self._close_open_turns(f"hub shutdown ({why})")
        self.emit("note", {"text": text, "shutdown": True,
                           "interrupted": running, "queued": queued})
        return text

    def _record_pid(self):
        """Persist the adapter's pid/pgid/start time before the handshake, so a
        hub crash mid-handshake still leaves a record of the orphan. With a
        keeper, the pid is the keeper's (the group leader) and the keeper
        record is what a restarted hub reattaches through."""
        c = self.client
        self.pid = getattr(getattr(c, "p", None), "pid", None)
        self.pgid = getattr(c, "pgid", None)
        self.pid_start = getattr(c, "start_token", None)
        # A new spawn: its descriptors (built right after this) get a new
        # pane token; the previous spawn's stops working.
        self.spawn_nonce = secrets.token_urlsafe(16)
        k = getattr(c, "keeper", None)
        self.keeper = ({"sock": str(k["sock"]), "dir": str(k.get("dir") or ""),
                        "pid": self.pgid} if k and self.pgid else None)
        self.save_meta()

    # ── the keeper: this pane's agent outlives a hub restart ────────────
    def _keeper_spec(self):
        """Where this pane's keeper listens, or None to fork the adapter
        directly (CORRAL_LIGHT_KEEPER=0, or a pane with no dir)."""
        if not KEEPER_ENABLED or getattr(self, "dir", None) is None:
            return None
        if (AGENTS.get(self.agent) or {}).get("keeper") is False:
            return None                # the lane opts out (see its spec)
        sock = keeper_sock_path(self.id, self.dir)
        return {"sock": sock, "dir": self.dir / "keeper"} if sock else None

    def _durable(self):
        """Does a keeper hold this pane's agent (so a hub restart keeps it)?"""
        c = self.client
        return bool(c and c.alive and getattr(c, "keeper", None))

    def reattach(self):
        """Pick this pane's agent back up from the keeper a previous hub left
        it with. Returns True when attached; False (and the keeper record
        cleared) when the keeper is gone, so the caller may reap and the pane
        stays detached as before."""
        k = self.keeper
        if not k or self.state not in self.RESUMABLE:
            return False
        if not os.path.exists(k["sock"]):
            self.keeper = None
            return False
        self.mgr._reserve_live(self)
        try:
            if self._log is None:
                self._log = (self.dir / "events.jsonl").open("a", encoding="utf-8")
            with self._turn_lock:
                self._generation += 1
                gen = self._generation
            self.error = None
            self.dead_cause = self.dead_login = self.dead_sign_in = self.dead_stop = None
            self._expect_exit = False
            self.client = acp.AcpClient.reattach(k["sock"], k["pid"], self.cwd,
                                                 **self._bind(gen))
        except acp.AgentError as e:
            print(f"corral-light: pane {self.id}: keeper did not answer ({e})",
                  file=sys.stderr, flush=True)
            self.client = None
            self.state = "detached"
            self.keeper = None
            return False
        except Exception:
            if self.state == "starting":
                self.state = "detached"
            raise
        self._record_pid()
        prompt = next((o for o in self.client.adopted
                       if o.get("method") == "session/prompt"), None)
        others = [o for o in self.client.adopted if o is not prompt]
        if others:
            # Handshake-class requests from the old hub (set_config and the
            # like): nobody waits on them now; let their answers drop.
            for o in others:
                self.client._pending.pop(o["id"], None)
        if prompt:
            # Adopted whether or not the agent still runs: a turn that ended
            # while no hub listened has its answer in the unacked replay, and
            # it must settle (ledger, turn_end) before the exit is reported.
            self._adopt_turn(prompt["id"], gen)
        elif self.client.p.poll() is None and self.state != "dead":
            self.state = "needs-you" if self.pending else "ready"
        # (Not alive and nothing to adopt: the reader marks it dead itself.)
        self.emit("reattached", {"adoptedTurn": bool(prompt),
                                 "spooled": (self.client.hello or {}).get("spooled") or 0,
                                 "pid": self.pid}, activity=False)
        self.save_meta()
        return True

    def _adopt_turn(self, rid, gen):
        """A turn the previous hub dispatched is still running: own it. The
        ledger's one `dispatched` turn is the one in flight; its answer lands
        as a normal turn_end."""
        lg = self._turns()
        open_ = lg.open_turns()
        running = [r for r in open_ if r.get("state") == "dispatched"]
        tid = running[-1]["turn"] if running else None
        text = (running[-1].get("text") or "") if running else ""
        for r in open_:
            if not running or r is not running[-1]:
                # Queued behind it in the old hub's memory: gone with that hub.
                lg.mark(r["turn"], "interrupted",
                        why="the hub stopped before this queued message was sent",
                        was=r.get("state"))
        with self._turn_lock:
            self._in_flight = _QueuedText(text, tid)
            self._turn_running = True
        if self.state != "dead":         # the reader may have seen the exit already
            self.state = "needs-you" if self.pending else "busy"

        def wait():
            try:
                r = self.client.await_adopted(rid)
            except acp.AgentError as e:
                with self._turn_lock:
                    if self._generation != gen:
                        return
                    self._turn_running = False
                    self._in_flight = None
                lg.mark(tid, "interrupted", why=str(e), was="dispatched")
                if self.state != "dead" and not self._expect_exit:
                    self._dead(str(e))
                return
            with self._turn_lock:
                if self._generation != gen:
                    return
                self._in_flight = None
            lg.mark(tid, "completed", stopReason=(r or {}).get("stopReason"),
                    adopted=True)
            self._flush_text()
            self._flush_thought()
            self.emit("turn_end", {"stopReason": (r or {}).get("stopReason"),
                                   "usage": self.usage, "turn": tid,
                                   "quota": getattr(self, "quota", None) or {},
                                   "queued": len(self._queue), "adopted": True})
            with self._turn_lock:
                self._turn_running = False
                more = bool(self._queue) and not self.held
                if more:
                    self._turn_running = True
            with _state_lock(self):         # never over an exit landing now
                if self.state != "dead":
                    self.state = "needs-you" if self.pending else ("busy" if more else "ready")
            if more:
                threading.Thread(target=self._drain, daemon=True).start()
            if self.worktree_id:
                self.mgr.worktree_turn_ended(self)
        threading.Thread(target=wait, daemon=True, name=f"adopt-{self.id}").start()

    def _bind(self, gen):
        """Callbacks for one attachment; events from a superseded one are dropped."""
        def on_event(kind, data):
            if gen != self._generation:
                return
            self._on_event(kind, data)

        def on_permission(req):
            if gen != self._generation:
                return
            self._on_permission(req)
        return {"on_event": on_event, "on_permission": on_permission}

    def _on_event(self, kind, data):
        # Each buffer flushes when anything else arrives, so stream order holds.
        if kind != "agent_message_chunk":
            self._flush_text()
        if kind != "agent_thought_chunk":
            self._flush_thought()       # one coalesced event, in stream order
        if kind == "agent_message_chunk":
            # Coalesced (TEXT_FLUSH_S): a replayed chunk is dropped here, not
            # buffered, or it would surface after the replay guard lifts.
            if not self._replaying:
                self._buffer_text((data.get("content") or {}).get("text", ""))
        elif kind == "agent_thought_chunk":
            # Coalesced: buffered here and emitted once by _flush_thought when any other
            # event arrives, so thought fragments cannot flood the event ring.
            if not getattr(self, "_thought_acc", ""):
                _core._hold(self, "thought")
            self._thought_acc = (getattr(self, "_thought_acc", "") or "") + \
                (data.get("content") or {}).get("text", "")
        elif kind in ("tool_call", "tool_call_update"):
            self.emit("tool", tool_event(data))
            if self.worktree_id and not self._replaying:
                self._worktree_guard(data)
        elif kind == "keeper_replayed":
            if data.get("dropped"):
                self.emit("note", {"text": f"{data['dropped']} line(s) the agent wrote "
                                           f"while no hub was listening were dropped: "
                                           f"the keeper's outbox was full"})
        elif kind == "stall_notice":
            # Informational only: a clock can't tell a wedged agent from a slow one.
            self.emit("note", {"text": data.get("text") or "no output for a "
                                       "while — still attached and waiting"})
        elif kind == "permission_expired":
            # Drop the expired request from `pending` and record why in the transcript.
            rid = data.get("requestId")
            if self.pending.pop(rid, None) is not None:
                self.emit("permission_expired",
                          {"requestId": rid,
                           "reason": data.get("reason") or "expired"})
            if self.state == "needs-you" and not self.pending:
                self.state = "ready"
        elif kind == "available_commands_update":
            # The agent's own command list, merged over the local skill catalog.
            advertised = [{"name": c.get("name"), "description":
                           (c.get("description") or "")[:160]}
                          for c in (data.get("availableCommands") or [])
                          if c.get("name")]
            merged = {c["name"]: c for c in self.commands}
            for command in advertised:
                if command["name"] in merged:
                    merged[command["name"]].update(command)
                else:
                    merged[command["name"]] = command
            self.commands = sorted(merged.values(), key=lambda item: item["name"])[:400]
            self.emit("commands", {"n": len(self.commands)})
        elif kind == "plan":
            self.emit("plan", {"entries": (data.get("entries") or [])[:20]})
        elif kind == "usage_update":
            self._on_usage_update(data)
        elif kind == "agent_exit":
            # A deliberate kill (pause) reports its exit asynchronously; ignore it.
            if self._expect_exit:
                return
            # Settle first, then say `dead`: anyone who sees dead must also
            # see its question closed and its cards gone (CI 2026-10-31: a
            # reader saw dead with the question still open).
            self._drop_held_peers("dead")
            self._clear_pending("agent_exit")
            self._clear_question("dead")
            if data.get("closed"):
                with _state_lock(self):
                    self.state = "dead"
                # Deliberate: not a fault. Unless the pane already recorded
                # why it died (the drain closed the client AFTER an auth
                # error): a keeper's exit frame lands late, and must not
                # wipe that reason.
                if not self.error:
                    self.error = None
                self.emit("closed", {"reason": data.get("reason")})
            else:
                self._dead(data.get("reason"))

    def _on_usage_update(self, data):
        """Merge one ACP `usage_update` into `usage`; never replace it.

        A Claude rate-limit notice (`_meta["_claude/rateLimit"]`) is split off
        into the per-window `quota` store and handed to the module feed at once
        (an interrupted turn or a hub restart keeps it). The rest is merged key
        by key, so a notice cannot erase `cost` and a later plain update cannot
        erase a window. `used` may be absent (the patched adapter sends a notice
        before the turn's first usage). Nothing is computed or rescaled.
        """
        if not isinstance(data, dict):
            return
        meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
        rate = meta.get("_claude/rateLimit")
        merged = dict(self.usage or {})
        for k, v in data.items():
            if k != "_meta":
                merged[k] = v
        rest = {k: v for k, v in meta.items() if k != "_claude/rateLimit"}
        if rest:
            old = merged.get("_meta") if isinstance(merged.get("_meta"), dict) else {}
            merged["_meta"] = dict(old, **rest)
        self.usage = merged
        if isinstance(rate, dict) and not getattr(self, "_replaying", False):
            windows = _feed.quota_windows(rate)
            have = dict(getattr(self, "quota", None) or {})
            for k, obs in windows.items():
                have[k] = _feed.merge_window(have.get(k), obs)
            self.quota = have
            try:
                _feed.note_quota(self, windows)
            except Exception as e:                  # noqa: BLE001 — never kills the reader
                print(f"corral-light: quota not written to the module feed: "
                      f"{type(e).__name__}", file=sys.stderr, flush=True)

    def resume_at(self):
        """The soonest armed "carry on" job for this stopped pane, or None."""
        if self.state != "dead":
            return None
        jobs = getattr(getattr(self.mgr, "schedule", None), "jobs", None) or ()
        return min((j["at"] for j in list(jobs) if j.get("pane_id") == self.id
                    and j.get("action") == "resume" and not j.get("failed")
                    and not j.get("paused")), default=None)

    def _dead(self, reason):
        """Record that the agent stopped on its own.

        Auth deaths carry a plain-English remedy, a `cause`, and the login they
        died under, so auth_sweep resumes them only after a new sign-in.
        """
        # Lanes with their own vendor login did not die of the Claude login:
        # auth_sweep resumes "auth" deaths on a new Claude sign-in, and the
        # Claude remedy would send the operator to the wrong vendor.
        own_login = self.agent in OWN_LOGIN_LANES
        auth_shaped = claude_auth.is_auth_error(reason)
        cause = "auth" if auth_shaped and not own_login else None
        self._flush_text()              # its last words land before `dead`
        self._flush_thought()
        # Reason first, then state: anyone who sees `dead` also sees why. An
        # exit with no reason of its own (the reap after a failed start) keeps
        # the reason already given.
        if reason or not (self.state == "dead" and self.error):
            if not (own_login and auth_shaped):
                self.error = claude_auth.explain(reason)
            else:
                self.error = lane_auth_remedy(self.agent, reason)
        self.dead_cause = cause
        if reason or self.dead_stop is None:
            self.dead_stop = stops.classify(reason)
        self.dead_sign_in = self.agent if own_login and auth_shaped else None
        self.dead_login = (claude_auth.status().get("refreshExpiresAt")
                           if cause else None)
        with _state_lock(self):
            self.state = "dead"
        self.emit("dead", {"reason": self.error, "cause": cause,
                           "signIn": self.dead_sign_in})



    # ── lifecycle ────────────────────────────────────────────────────────
    def start(self):
        self._expect_exit = False        # a NEW process; its exit is real news
        try:
            spec = AGENTS[self.agent]
            env = spawn_env(spec, self._config_dir(), self.posture)
            env["CORRAL_PANE_ID"] = self.id      # tools can tell which pane they run in
            argv, env, strip = self._launch(spec, env)
            self.client = acp.AcpClient(argv, self.cwd, env=env, strip_env=strip,
                                        keeper=self._keeper_spec(),
                                        **self._bind(self._generation))
            self._record_pid()
            info = self.client.initialize()
            self._note_caps(info)
            if self.budget_usd:
                # Claude reports cost only when a turn ends, so only Claude can
                # stop one part-way. It counts this process: a resume lifts it.
                new = self.client.request("session/new", {
                    "cwd": str(self.cwd), "mcpServers": self._mcp_servers() or [],
                    "_meta": {"claudeCode": {"options": {"maxBudgetUsd": self.budget_usd}}}},
                    timeout=120) or {}
            else:
                new = self.client.new_session_full(self.cwd, self._mcp_servers())
            self.acp_session = new.get("sessionId")
            self._absorb_config(new.get("configOptions") or [])
            if self.agent == "grok" and not self.config.get("model"):
                # Grok reports configOptions: null. Record its model as display-only (no
                # options, so never a picker) and persist it so the dialog can show it.
                from grok_launcher import resolve_default_model, resolve_grok
                grok_bin = resolve_grok()
                model = resolve_default_model(grok_bin) if grok_bin else None
                if model:
                    self.config["model"] = {"value": model, "name": "Model",
                                            "realId": "model", "options": []}
                    self.model = model
                    self.mgr.remember_catalog(self.agent, self.config)
            self._apply_wants()
            self._apply_reviewer_modes()     # a reviewer's read-only mode, every time
            self.state = "ready"
            self.emit("ready", {
                "agent": self.agent, "cwd": self.cwd, "posture": self.posture,
                "acpSession": self.acp_session, "model": self.model,
                "effort": self.effort, "config": self.config,
                "agentInfo": info.get("agentInfo", {})})
            self.save_meta()
        except acp.AgentError as e:
            # The handshake can fail after a successful spawn; reap the process group
            # rather than orphan it.
            self._reap_failed_client()
            self._dead(str(e))
        except Exception as e:              # noqa: BLE001
            # Anything else (an unreadable config dir, a failed save) must not
            # leave the pane `starting` for good: that refuses resume, /clear
            # and every review action. Dead is resumable and discardable.
            self._reap_failed_client()
            self._dead(f"could not start: {type(e).__name__}: {e}")
        return self




    def _apply_wants(self):
        """Re-impose this pane's posture, model and effort on a fresh session."""
        self._apply_lane_defaults()
        for cid, want in (("model", self.want_model), ("effort", self.want_effort)):
            if want and want != "default":
                try:
                    real_id = (self.config.get(cid) or {}).get("realId", cid)
                    r = self.client.set_config(self.acp_session, real_id, want)
                    self._absorb_config((r or {}).get("configOptions") or [])
                except acp.AgentError as e:
                    self.emit("note", {"text": f"could not set {cid}={want}: {e}"})
                    continue
                # An ack is not adoption: the adapter may silently resolve to a different
                # model. Report when the echoed value differs.
                got = (self.config.get(cid) or {}).get("value")
                if got != want:
                    self.emit("note", {"text": f"asked for {cid}={want}; "
                                               f"{AGENTS[self.agent]['label']} "
                                               f"is running {got!r}"})
        self.posture_enforced = self._apply_posture()

    def _apply_posture(self):
        """Set this pane's permission posture on the live session.

        Returns True only when the agent's echoed config confirms it; otherwise
        leaves a note in the pane and returns False.
        """
        spec = AGENTS[self.agent]
        label = spec["label"]
        via_argv = spec.get("posture_via_argv")
        if via_argv:
            # Argv lanes: the launcher turned the posture into the vendor's own
            # flag at spawn; say what that flag actually does.
            realized = via_argv.get(self.posture)
            if realized is None:
                self.emit("note", {"text": f"{label} has no mode for posture "
                                           f"{self.posture!r}; it runs under its "
                                           f"own default (a card for each shell "
                                           f"command it does not auto-allow)"})
                return False
            self.emit("note", {"text": f"posture {self.posture} on {label}: "
                                       f"{realized}"})
            return True
        if not spec.get("posture_via_acp_mode"):
            # Config-dir lanes: the posture was set (or not) at spawn.
            return posture_enforceable(spec)
        want = (spec.get("posture_modes") or POSTURE_MODE).get(self.posture)
        if want in (spec.get("forbidden_modes") or ()):
            # Belt and braces: a posture map must never reach a forbidden mode.
            self.emit("note", {"text": f"posture {self.posture!r} maps to {want!r}, which "
                                       f"{label} never runs in; left at its lane default"})
            return False
        cfg = self.config.get("mode") or {}
        allowed = {o["value"] for o in cfg.get("options") or []}
        if want is None:
            self.emit("note", {"text": f"no permission mode is mapped for "
                                       f"posture {self.posture!r}; left at "
                                       f"{label}'s own default"})
            return False
        if not cfg:
            self.emit("note", {"text": f"{label} did not advertise a permission "
                                       f"mode on this session; it runs under "
                                       f"its own default"})
            return False
        if allowed and want not in allowed:
            self.emit("note", {"text": f"{label} does not offer permission mode "
                                       f"{want!r} (it lists {sorted(allowed)}); "
                                       f"left at its own default"})
            return False
        if cfg.get("value") != want:
            try:
                r = self.client.set_config(self.acp_session,
                                           cfg.get("realId", "mode"), want)
                self._absorb_config((r or {}).get("configOptions") or [])
            except acp.AgentError as e:
                self.emit("note", {"text": f"could not set permissions to "
                                           f"{self.posture} ({want}): {e}"})
                return False
        got = (self.config.get("mode") or {}).get("value")
        if got != want:
            # The ack did not take.
            self.emit("note", {"text": f"asked {label} for permission mode "
                                       f"{want!r}; it reports {got!r}"})
            return False
        if spec.get("posture_modes"):
            # A lane's own mode names say little on their own: say what this one does.
            self.emit("note", {"text": f"posture {self.posture} on {label}: mode {got}"
                                       + (" (edits auto-approved; shell commands still ask)"
                                          if got == "auto_edit" else "")})
        return True

    # Values no lane default may carry, per config id.
    FORBIDDEN_DEFAULTS = {}

    def _apply_lane_defaults(self):
        """Apply this lane's default config if the agent advertised it; note either way."""
        spec = AGENTS[self.agent]
        for cid, value in (spec.get("default_config") or {}).items():
            if cid == "mode" and spec.get("forbidden_modes"):
                self._verify_lane_mode(value)
                continue
            if value in self.FORBIDDEN_DEFAULTS.get(cid, set()):
                self.emit("note", {"text": f"refusing lane default {cid}={value} "
                                           f"— not allowed as a default"})
                continue
            cfg = self.config.get(cid) or {}
            allowed = {o["value"] for o in cfg.get("options", [])}
            if not allowed or value not in allowed:
                self.emit("note", {"text": f"lane default {cid}={value} not offered "
                                           f"by {AGENTS[self.agent]['label']} "
                                           f"(offers {sorted(allowed) or 'nothing'}) "
                                           f"— left at {cfg.get('value')!r}"})
                continue
            if cfg.get("value") == value:
                continue
            try:
                r = self.client.set_config(self.acp_session,
                                           cfg.get("realId", cid), value)
                self._absorb_config((r or {}).get("configOptions") or [])
                self.emit("note", {"text": f"{cid} = {value} (lane default)"})
            except acp.AgentError as e:
                self.emit("note", {"text": f"could not set lane default "
                                           f"{cid}={value}: {e}"})
        self._apply_model_intent()

    def _verify_lane_mode(self, want):
        """Put a lane with `forbidden_modes` on its default permission mode, and
        prove it from the vendor's own reply, on every attachment (start,
        resume, /clear). Always sends the setter, whatever the cached config
        says: a cached value can be a previous attachment's. Raises
        acp.AgentError — the pane dies before ready — when the mode is not
        offered, the set fails, or the reply does not report `want`."""
        label = AGENTS[self.agent]["label"]
        forbidden = tuple(AGENTS[self.agent].get("forbidden_modes") or ())
        cfg = self.config.get("mode") or {}
        allowed = {o["value"] for o in cfg.get("options", [])}
        if want in forbidden:
            raise acp.AgentError(f"{label}: lane default mode {want!r} is itself forbidden")
        if want not in allowed:
            raise acp.AgentError(
                f"{label} does not offer permission mode {want!r} (offers "
                f"{sorted(allowed) or 'nothing'}); this lane never runs in "
                f"{', '.join(forbidden)} and will not start without {want!r}")
        real = cfg.get("realId", "mode")
        try:
            r = self.client.set_config(self.acp_session, real, want)
        except acp.AgentError as e:
            raise acp.AgentError(f"could not set {label} permission mode {want!r}: {e}")
        opts = (r or {}).get("configOptions") or []
        got = next((o.get("currentValue") for o in opts
                    if isinstance(o, dict) and o.get("id") == real), None)
        self._absorb_config(opts)
        if got != want:
            raise acp.AgentError(
                f"asked {label} for permission mode {want!r}; its reply reports "
                f"{got!r}. Refusing to run: this lane never runs in "
                f"{', '.join(forbidden)}, and only the vendor's reply proves the mode")
        self.emit("note", {"text": f"mode = {got} (lane default, confirmed by {label})"})

    def _apply_model_intent(self):
        """Put the session on the model the lane's intent names, whatever its id is today.

        Skipped when the pane carries its own model choice (that is applied next and
        wins). Raises acp.AgentError — a dead pane with the reason, never a silent
        downgrade — when nothing offered satisfies the intent or the agent will not
        take it.
        """
        intent = AGENTS[self.agent].get("model_intent")
        want = getattr(self, "want_model", None)
        if not intent or (want and want != "default"):
            return
        label = AGENTS[self.agent]["label"]
        cfg = self.config.get("model") or {}
        offered = [o["value"] for o in cfg.get("options", [])]
        pick = resolve_model_intent(offered, intent)
        if pick is None:
            raise acp.AgentError(
                f"{label} offers no model matching the lane intent "
                f"({intent['says']}); it offers {sorted(offered) or 'nothing'}. "
                f"Update model_intent in sessions.py, or open the pane with an "
                f"explicit model.")
        if cfg.get("value") != pick:
            r = self.client.set_config(self.acp_session, cfg.get("realId", "model"), pick)
            self._absorb_config((r or {}).get("configOptions") or [])
        got = (self.config.get("model") or {}).get("value")
        if got != pick:
            raise acp.AgentError(f"asked {label} for model {pick!r} (lane intent: "
                                 f"{intent['says']}); it reports {got!r}")
        how = "" if pick == intent.get("prefer") else (
            f", resolved from intent — {intent['prefer']!r} is no longer offered")
        self.emit("note", {"text": f"model = {pick} (lane intent{how})"})

    def set_config(self, config_id, value):
        # `mode` is the lane's own approval-mode option, validated like the rest.
        if config_id not in ("model", "effort", "fast", "mode"):
            raise ValueError(f"{config_id!r} is not settable from here")
        held = REVIEWER_CONFIG.get(self.agent, {}).get(config_id) if self.challenge_of else None
        if held is not None and value != held:
            raise ValueError(f"a blind reviewer stays at {config_id}={held}")
        if config_id == "mode" and value in (AGENTS.get(self.agent) or {}).get("forbidden_modes", ()):
            raise ValueError(f"{AGENTS[self.agent]['label']} never runs in permission "
                             f"mode {value!r}: it asks for nothing, so Corral shows no card")
        if self.review_at_end and config_id == "mode" and value not in REVIEW_AT_END_MODES:
            raise ValueError(f"Review at the end keeps the lane asking before shell "
                             f"commands: mode stays one of {list(REVIEW_AT_END_MODES)}")
        # No advertised options (e.g. Grok's null configOptions) is a refusal.
        cfg = self.config.get(config_id) or {}
        allowed = {o["value"] for o in cfg.get("options", [])}
        if not allowed:
            raise ValueError(f"{AGENTS[self.agent]['label']} does not offer a "
                             f"{config_id!r} setting")
        if value not in allowed:
            raise ValueError(f"{value!r} is not offered for {config_id}; "
                             f"the agent lists {sorted(allowed)}")
        if self.client is None:
            # Detached: store model/effort as preferences applied on resume.
            if config_id not in ("model", "effort"):
                raise ValueError(f"{config_id!r} needs a running agent — "
                                 f"resume this pane first")
            setattr(self, f"want_{config_id}", value)
            setattr(self, config_id, value)   # the pill shows the queued choice
            cfg["value"] = value
            self.save_meta()
            self.emit("config", {"model": self.model, "effort": self.effort,
                                 "config": self.config})
            return self.config.get(config_id)
        # Forward under the adapter's own id (`realId`); Corral's names are aliases.
        r = self.client.set_config(self.acp_session, cfg.get("realId", config_id), value)
        self._absorb_config((r or {}).get("configOptions") or [])
        self.emit("config", {"model": self.model, "effort": self.effort,
                             "config": self.config})
        return self.config.get(config_id)

    def _config_dir(self):
        d = seed_config_dir(self.dir / "config", self.posture)
        link_project_memory(d, self.cwd)
        return d

    def send(self, text, via=None, expect=None, images=None):
        # Validate `via` before anything is resumed, titled or queued.
        via = _core.check_via(via)
        # A reply from a rail card names what the card showed (`expect`, see
        # reply_target). Checked first, so a stale one neither resumes, clears
        # nor titles anything; checked again under the turn lock below.
        if expect is not None:
            self._check_reply(expect)
        # /clear is Corral's, on EVERY lane, and it is checked before the
        # resume below: clearing a paused pane means "start it fresh", and
        # loading the old conversation only to throw it away is wasted work.
        if (text or "").strip() == "/clear":
            return self.clear_context(via)
        if self.worktree_id:
            self._refuse_blocked_worktree()
            if self.held and self.state in self.RESUMABLE:
                raise ValueError("a review action is running on this pane; "
                                 "send again when it finishes")
        # Dead too, since 2026-09-28 (P0-a'): typing into a pane whose agent
        # stopped means "bring it back", exactly as it does for a paused one.
        # resume() parks — never sends — whatever was queued when it died.
        images = [str(x) for x in (images or [])]
        if len(images) > IMAGES_PER_MESSAGE:
            raise ValueError(f"at most {IMAGES_PER_MESSAGE} images in one message")
        for sha in images:
            if self.image_path(sha) is None:
                raise ValueError("that image is not on this pane any more: paste it again")
        if self.state in self.RESUMABLE:
            if not (text or "").strip() and not images:
                raise ValueError("empty prompt")
            self.resume()            # implicit: typing into a pane means using it
            if self.state == "dead":
                raise acp.AgentError(self.error or "could not resume")
        if self.state == "dead":
            raise acp.AgentError(f"pane is dead: {self.error}")
        if not self.client or not self.client.alive:
            raise acp.AgentError("agent is not running")
        text = (text or "").strip()
        if not text and not images:
            raise ValueError("empty prompt")
        if images and not self.accepts_images():
            raise ValueError(f"{AGENTS[self.agent]['label']} does not take images (its agent did not "
                             f"say it can): describe it, or save it and give the path")
        if len(text) > MAX_PROMPT:
            raise ValueError(f"prompt exceeds {MAX_PROMPT} chars")
        # The first prompt names the conversation. Compare against the default title,
        # not the (bounded) event ring.
        if not self.title_locked and self.title == self._default_title(self.agent, self.cwd):
            first = " ".join(text.split())[:42] or "an image"
            self.title = first + ("…" if len(" ".join(text.split())) > 42 else "")
            self.save_meta()      # or a restart restores the generic name back
        # Light intercepts nothing: every message goes to the agent.
        # One turn at a time per pane; extra messages queue in order, bounded.
        with self._turn_lock:
            if expect is not None:
                self._check_reply(expect)
            if len(self._queue) >= MAX_QUEUED_TURNS:
                raise ValueError(
                    f"{MAX_QUEUED_TURNS} messages already waiting on this pane "
                    f"— it is still working through them")
            # Durable before acknowledged: refuse the send if the turn can't be fsynced.
            try:
                tid = self._turns().accept(text)
            except OSError as e:
                raise ValueError(f"could not record this turn durably, so it "
                                 f"was not accepted: {e}")
            # The null ledger (a pane with no durable record) returns no id;
            # a turn still needs one for its `turn_end` to be matched to it.
            tid = tid or _core.new_turn_id()
            user = {"text": text, "turn": tid}
            if images:
                user["images"] = [{"sha": h, "type": self._image_type(h)} for h in images]
            if via:
                user["via"] = via
            self.emit("user", user)
            self._note_turn(via)     # a human turn answers an open question
            # (/clear never reaches here: send() hands it to clear_context.)
            # The queue-and-drain half is shared with peer delivery (DESIGN-5
            # S7); everything ABOVE this line is what makes it the human's.
            agent_text = text
            if self._preamble_due:            # D15: once, on the first prompt
                agent_text = WORKTREE_PREAMBLE + "\n\n" + text
                self._preamble_due = False
            item = _QueuedText(agent_text, tid)
            item.shown = text or f"({len(images)} image{'s' if len(images) != 1 else ''})"
            item.images = tuple(images)
            self._dispatch(item)
            self._queue_changed()
            return tid

    def _drain(self):
        """Run queued prompts strictly in order until the pane is empty.

        Bound to the attachment it started on: once /clear, resume or pause
        retires it (a new generation), it touches nothing and sends nothing,
        and it never sends while a review action holds the pane."""
        with self._turn_lock:
            born = self._generation
        while True:
            with self._turn_lock:
                if self._generation != born:
                    return              # retired: a newer attachment owns the pane
                # Read the client inside the lock: pause() can set it to None concurrently.
                client = self.client
                gen = born
                # Re-admit replies held behind the turn that just ended.
                self._release_held_peers_locked()
                if self.held or not self._queue or self.state == "dead" or client is None:
                    self._turn_running = False   # a hold's release restarts the drain
                    return
                text = self._queue.pop(0)
                self._queue_changed()
                # Re-check for a pending card: a peer turn never runs while one is open.
                if getattr(text, "peer", False) and self.pending:
                    self._peer_withdrawn(text, "card-pending")
                    continue
                # Kept while in flight so a shutdown note can name it.
                self._in_flight = text
            lg = self._turns()
            tid = getattr(text, "turn", None)
            if self.worktree_id and self._refuse_queued_into_blocked_branch(text, gen, lg):
                return
            with self._turn_lock:
                # The gate ran git outside the lock: check nothing moved meanwhile.
                if self._generation != gen:
                    return              # /clear or pause already accounted for it
                if self.held:
                    self._queue.insert(0, text)
                    self._queue_changed()
                    self._in_flight = None
                    self._turn_running = False
                    return
            lg.mark(tid, "dispatched")
            # Which queued message the agent is on now: a terminal waiting on
            # a later one (`corral-light say`) shows only its own turn.
            self.emit("turn_start", {"turn": tid}, activity=False)
            try:
                imgs = self._image_blocks(getattr(text, "images", ()))
                r = (client.prompt(self.acp_session, text, images=imgs) if imgs
                     else client.prompt(self.acp_session, text))
            except acp.AgentError as e:
                with self._turn_lock:
                    if self._generation != gen:
                        # A newer attachment owns the pane state now; touch nothing.
                        return
                    # Do not silently swallow what was still waiting.
                    lost, self._queue = self._queue, []
                    dropped = len(lost)
                    self._turn_running = False
                    self._in_flight = None
                lg.mark(tid, "interrupted", why=str(e), was="dispatched")
                if getattr(text, "peer", False):
                    self.emit("peer_result", {"turn": tid, "delivered": False,
                                              "reason": str(e)}, activity=False)
                for t in lost:
                    lg.mark(getattr(t, "turn", None), "interrupted",
                            why="the agent stopped before it was sent",
                            was="accepted")
                # Prompts have no deadline, so the agent died or closed stdin.
                # Record the death and its reason FIRST, then close(): the
                # close's own exit event (late, under a keeper) is expected
                # and must not overwrite the reason.
                self._drop_held_peers("dead")
                self._dead(str(e) + (
                    f" ({dropped} queued message(s) were not sent)" if dropped else ""))
                self._expect_exit = True
                client.close()           # reaps any surviving members of the group
                return
            except Exception as e:              # noqa: BLE001
                # A bug in us: fail loudly in the transcript and keep the pane usable.
                with self._turn_lock:
                    if self._generation != gen:
                        return
                    lost, self._queue = self._queue, []
                    dropped = len(lost)
                    self._turn_running = False
                    self._in_flight = None
                # Unknown whether the agent ran it: `uncertain`, never replayed.
                lg.mark(tid, "uncertain", why=f"{type(e).__name__}: {e}")
                for t in lost:
                    lg.mark(getattr(t, "turn", None), "interrupted",
                            why="dropped after an internal error", was="accepted")
                self.emit("note", {
                    "text": f"the turn could not be run ({type(e).__name__}: {e})"
                            + (f"; {dropped} queued message(s) were dropped"
                               if dropped else "")})
                if self.state not in ("dead", "detached"):
                    self.state = "ready"
                return
            with self._turn_lock:
                if self._generation != gen:
                    return
                self._in_flight = None
            lg.mark(tid, "completed", stopReason=(r or {}).get("stopReason"))
            self._flush_text()          # a throttled tail is written before turn_end
            self._flush_thought()       # a turn ending on a thought still shows it
            self.emit("turn_end", {"stopReason": (r or {}).get("stopReason"),
                                   "usage": self.usage, "turn": tid,
                                   "quota": getattr(self, "quota", None) or {},
                                   "queued": len(self._queue)})
            if self.state != "dead":
                self.state = "needs-you" if self.pending else (
                    "busy" if self._queue else "ready")
            if self.worktree_id:
                self.mgr.worktree_turn_ended(self)

    # ── own-branch worktrees: the held queue (D11) ──────────────────────────

    def _refuse_queued_into_blocked_branch(self, text, gen, lg):
        """The gate again, just before a queued turn is sent: the turn before it
        may have switched the branch, or an op may have become unknown since
        it was queued. If blocked, this turn and the rest of the queue are not
        sent, each named in a note. Returns True when it stopped the drain."""
        why = self.mgr._worktree_blocked_reason(self.mgr.worktree_entry(self))
        if not why:
            return False
        with self._turn_lock:
            if self._generation != gen:
                return True                 # a newer attachment owns the pane
            lost, self._queue = [text] + list(self._queue), []
            self._turn_running = False
            self._in_flight = None
        self.worktree_blocked = why
        for t in lost:
            lg.mark(getattr(t, "turn", None), "interrupted", why=f"not sent: {why}",
                    was="accepted")
            if getattr(t, "peer", False):
                self.emit("peer_result", {"turn": getattr(t, "turn", None),
                                          "delivered": False, "reason": why}, activity=False)
        names = "; ".join(repr(t[:PARKED_PREVIEW_CHARS] +
                               ("…" if len(t) > PARKED_PREVIEW_CHARS else "")) for t in lost)
        self.emit("note", {"text": f"{len(lost)} queued message(s) were not sent: {why}: "
                                   f"{names}", "parked": lost})
        if self.state not in ("dead", "detached"):
            self.state = "ready"
        return True

    def _refuse_blocked_worktree(self):
        """Raise ValueError if this pane's own branch must not get new work: an
        op with an unknown outcome or not yet settled, or a worktree that is
        trashed or gone. While this pane's own action holds it, that action's
        `intent` op is its own; sends then queue behind the hold (D11)."""
        why = self.mgr._worktree_blocked_reason(self.mgr.worktree_entry(self),
                                                include_intent=not self.held)
        self.worktree_blocked = why
        if why:
            raise ValueError(why)

    def _dispatch(self, item, at=None):
        """As the core's, except that while a review action holds the pane the
        prompt is queued and no drain starts, and nothing (a peer message
        included) is dispatched into a blocked own branch."""
        if self.worktree_id:
            self._refuse_blocked_worktree()
        if self.held:
            if at is None:
                self._queue.append(item)
            else:
                self._queue.insert(at, item)
            return
        return super()._dispatch(item, at)

    WRITE_KINDS = ("edit", "delete", "move")

    def _worktree_guard(self, data):
        """An edit/delete/move tool event outside the worktree (and its admin dir)
        cancels the turn and tells the user at once (§2.6). The write already
        happened; the point is hearing about it now, not at review. Shell
        commands usually report only their cwd, so they are not covered."""
        if data.get("kind") not in self.WRITE_KINDS:
            return
        e = self.mgr.worktree_entry(self)
        if not e:
            return
        allowed = [os.path.realpath(e["path"]),
                   os.path.realpath(Path(e["common_dir"]) / "worktrees" / e["admin_name"])]
        base = _wt.agent_cwd(e)
        outside = []
        for loc in data.get("locations") or []:
            raw = (loc or {}).get("path")
            if not raw:
                continue
            real = os.path.realpath(raw if os.path.isabs(raw) else base / raw)
            if not any(real == a or real.startswith(a + os.sep) for a in allowed):
                outside.append(raw)
        if not outside:
            return
        if getattr(self, "_escape_turn", None) == self._in_flight and self._in_flight is not None:
            return                                  # one card per turn
        self._escape_turn = self._in_flight
        self.emit("worktree", {"escape": {"paths": outside[:8], "tool": data.get("title"),
                                          "kind": data.get("kind")}})
        self.emit("note", {"text": "this agent changed a file outside its own branch: "
                                   + ", ".join(outside[:8]) + " — its turn was stopped"})
        threading.Thread(target=self._cancel_quietly, daemon=True).start()

    def _cancel_quietly(self):
        with contextlib.suppress(Exception):
            self.cancel()

    def worktree_view(self):
        """What the browser shows for this pane's own branch, or None."""
        if not self.worktree_id:
            return None
        e = self.mgr.worktree_entry(self) or {}
        branch = (e.get("branch") or "")[len("refs/heads/"):]
        return {"id": self.worktree_id, "branch": branch, "path": e.get("path"),
                "repo": e.get("repo_top"), "subdir": e.get("subdir"),
                "base": (e.get("base_ref") or "")[len("refs/heads/"):],
                "baseSha": e.get("base_sha"), "phase": e.get("phase"),
                "blocked": self.worktree_blocked, "held": self.held,
                "summary": self.worktree_summary,
                "published": e.get("published"), "lastCommit": e.get("last_commit"),
                "reviewAtEnd": bool(self.review_at_end),
                "reviewedDigest": self.reviewed_digest,
                "challenges": self.challenge_view(),
                "tests": self.test_view(e)}

    def test_view(self, entry=None):
        """The review card's test badge: whether a command is configured and
        the sandbox can run it, and each attempt, marked stale once the
        command or the sandbox profile it ran under is no longer current.
        (A different tree is the browser's to see: it knows the one on screen.)"""
        e = entry if entry is not None else (self.mgr.worktree_entry(self) or {})
        out = {"configured": False, "configError": None, "argv": None, "timeout": None,
               "available": None, "why": "", "cmd": None,
               "configPath": str(_trn.config_path()), "repo": e.get("repo_top")}
        try:
            cmd = _trn.command_for(e["repo_top"]) if e.get("repo_top") else None
        except _trn.ConfigError as err:
            cmd, out["configError"] = None, str(err)[:300]
        if cmd:
            out.update(configured=True, argv=cmd["argv"], timeout=cmd["timeout"],
                       cmd=_trn.command_digest(cmd))
        avail = _sbx_mod.test_available(cached_only=True)
        if avail is not None:
            out["available"], out["why"] = bool(avail[0]), avail[1]
        now = (out["cmd"], _sbx_mod.TEST_PROFILE_VERSION)
        out["attempts"] = [dict(t, stale=(t.get("cmd"), t.get("profile")) != now)
                           for t in list(self.tests or ())]
        return out

    def challenge_view(self):
        """The challenges, newest first, each marked stale once the branch has
        changed since it was frozen (C6)."""
        now = (self.worktree_summary or {}).get("digest")
        return [dict(c, stale=bool(now and c.get("digest") and c["digest"] != now))
                for c in list(self.challenges or ())]

    def _mcp_servers(self):
        """The core's servers plus the flow progress tools (progress_mcp) and
        the panel tools (panel_mcp). A blind reviewer gets neither."""
        servers = super()._mcp_servers()
        if self.challenge_of:
            return servers
        mine = [d for d in (progress_mcp.descriptor(self), self._panel_mcp()) if d]
        names = {d["name"] for d in mine}
        return [d for d in servers if d.get("name") not in names] + mine

    def _panel_mcp(self):
        """The panel tools descriptor: a fresh token, like the seat tools'."""
        import panel_mcp
        if not _core.PEER_HUB_URL or str(self.agent).startswith("host:"):
            return None
        if (AGENTS.get(self.agent) or {}).get("mcp") is False:
            return None
        return panel_mcp.descriptor(self, _core.PEER_HUB_URL, self.mgr.mint_pane_token(self))

    def _native_mcp(self):
        """A blind reviewer gets no seat tools: it must not message other panes."""
        if self.challenge_of:
            return None
        return super()._native_mcp()

    def _launch(self, spec, env):
        """(argv, env, strip_env) for this pane's agent process. A reviewer
        started sandboxed runs in the reviewer sandbox on every spawn, resume
        included, and refuses to start without it (review_sandbox.py)."""
        strip = tuple(strip_prefixes())
        if not (self.challenge_of and self.review_sandboxed):
            return spec["argv"], env, strip
        ok, why = _sbx.available()
        if not ok:
            raise acp.AgentError(f"the reviewer sandbox is unavailable: {why}")
        if not self.review_tree or not os.path.isdir(self.review_tree):
            raise acp.AgentError("the frozen tree this reviewer read is gone")
        why = review_login_refusal(self.agent, spec.get("label") or self.agent,
                                   Manager.REVIEW_LOGIN_MIN_S)
        if why:
            raise acp.AgentError(why)
        # Its only network: this pane's egress proxy, on a socket in its dir.
        eg = getattr(self, "_egress", None)
        if eg is None or eg.closed:
            (self.dir / "egress").mkdir(mode=0o700, exist_ok=True)
            self._egress = eg = _egress.Egress(
                self.dir / "egress" / "s.sock", self.agent,
                on_host=lambda host, ok: self.mgr._challenge_egress(self, host, ok))
        # Of this hub's state the reviewer sees only its egress socket's dir
        # (read-only) and its lane config (a throwaway overlay). Never the pane
        # dir, whose meta.json marks it a sandboxed reviewer, and nothing it
        # writes outlives it, so the hub never reads back what it planted.
        scratch = [Path(env["CLAUDE_CONFIG_DIR"])] if env.get("CLAUDE_CONFIG_DIR") else []
        argv, env = _sbx.wrap(spec["argv"], env, lane=self.agent, cwd=self.cwd,
                              state=STATE, tree_dir=self.review_tree,
                              ro_dirs=[self.dir / "egress"], scratch_dirs=scratch,
                              egress=eg.path)
        return argv, env, strip + _sbx.DROP_ENV

    def _apply_reviewer_modes(self):
        """On every start and resume of a reviewer: its lane's most read-only
        mode, read back, over whatever lane default was just applied. A lane
        that will not switch stops the pane before any prompt."""
        if not self.challenge_of:
            return
        for cid, want in REVIEWER_CONFIG.get(self.agent, {}).items():
            try:
                got = (self.set_config(cid, want) or {}).get("value")
            except (ValueError, acp.AgentError) as err:
                got = f"refused: {err}"
            if got != want:
                raise acp.AgentError(f"{AGENTS[self.agent].get('label', self.agent)} would "
                                     f"not switch {cid} to {want!r} (it reads {got!r}); "
                                     f"no prompt was sent")

    def _decline_for_reviewer(self, req):
        """A blind reviewer has no reason to write, run or fetch anything: the
        hub declines every permission it asks for, once, and records it on the
        challenge (a reviewer asking is a sign the diff tried to steer it).
        False (a card, as today) only when the agent offers no way to decline."""
        opt = next((o for o in req.get("options") or []
                    if str(o.get("kind", "")) == "reject_once"), None) or next(
            (o for o in req.get("options") or []
             if str(o.get("kind", "")).startswith("reject")), None)
        if not opt or not opt.get("optionId") or not self.client:
            return False
        if not self.client.answer_permission(req.get("requestId"), opt["optionId"]):
            return False
        tc = req.get("toolCall") or {}
        size, digest = perm_digest(req)
        self.emit("permission_auto", {
            "requestId": req.get("requestId"), "title": tc.get("title"),
            "kind": tc.get("kind"), "paths": [], "digest": digest, "bytes": size,
            "optionId": opt["optionId"], "optionKind": str(opt.get("kind")),
            "why": "a blind reviewer is read-only"})
        try:
            self.mgr._challenge_declined(self, tc)
        except Exception as err:                     # noqa: BLE001 — the decline stands
            print(f"corral-light: could not record a reviewer's declined action: {err!r}",
                  file=sys.stderr, flush=True)
        return True

    def release_hold(self, drain):
        """End a review action's hold. `drain`: run what queued meanwhile (after
        Commit or Publish); otherwise keep it visible as not sent (Discard, failure)."""
        parked, live = [], False
        with self._turn_lock:
            if not drain and self._queue:
                # Taken in the same critical section that ends the hold, so a
                # send arriving now cannot dispatch what is about to be parked.
                parked, self._queue = list(self._queue), []
                live = self.client is not None and self.client.alive
                if not live:                # a dead attachment: retire any stale drain
                    self._turn_running = False
                    self._generation += 1
            self.held = False
            if drain and self._queue and self.state not in ("dead", "detached") \
                    and not self._turn_running:
                self.state = "busy"
                self._turn_running = True
                threading.Thread(target=self._drain, daemon=True).start()
                return
        if parked:
            self._report_parked(parked, live)

    def _on_permission(self, req):
        """Worktree panes never offer "allow always": Phase 0 showed Claude saves
        such rules to the MAIN checkout's .claude/settings.local.json, so one
        worktree's approval would widen every later session there.

        "Review at the end" (Part B): an edit whose every path is provably inside
        the worktree is allowed once here, recorded as `permission_auto`, and
        the grant moves to the review of the frozen diff. Anything in doubt
        raises today's card unchanged.

        A blind reviewer (Part C) is declined outright: see
        `_decline_for_reviewer`."""
        if self.challenge_of:
            if self._decline_for_reviewer(req):
                return None
            # The agent offered no way to decline: the card offers refusals
            # only, and answer() refuses an allow for a reviewer regardless.
            req = dict(req, options=[o for o in req.get("options") or []
                                     if str(o.get("kind", "")).startswith("reject")])
        if self.worktree_id:
            opts = req.get("options") or []
            kept = [o for o in opts if str(o.get("kind", "")) != "allow_always"]
            if kept and len(kept) != len(opts):
                req = dict(req, options=kept)
            if self.review_at_end and self._auto_allow(req):
                return None
        return super()._on_permission(req)

    # rawInput keys that name the file a write tool touches (Part B, §2.2).
    PATH_KEYS = ("file_path", "path", "notebook_path", "old_path", "new_path", "destination")
    # rawInput keys seen to carry the edit's text, never a path (Claude and
    # Grok, docs/ux-10x-phase0.md). Code often contains "/", so these are not
    # held to the path-like rule; every other key is.
    CONTENT_KEYS = ("old_string", "new_string", "replace_all", "content", "variant", "edits")
    EDIT_ITEM_KEYS = frozenset(("old_string", "new_string", "replace_all"))
    LOCATION_KEYS = frozenset(("path", "line"))

    @staticmethod
    def _path_like(v):
        """Could this unrecognised rawInput value name a file outside the
        tree? A separator, a parent step or a home shorthand anywhere in it."""
        blob = json.dumps(v, default=str)
        return "/" in blob or ".." in blob or "~" in blob

    def _in_tree_write(self, req):
        """The paths of a write request when every one of them resolves inside
        this pane's worktree and outside any git admin dir, else None. Fails
        closed: no path, an unknown kind, an unknown path-like key, a path
        that is not a string, or any doubt at all -> None."""
        tc = req.get("toolCall") or {}
        if tc.get("kind") not in self.WRITE_KINDS:
            return None
        e = self.mgr.worktree_entry(self)
        if not e or e.get("phase") != "active":
            return None
        raw_paths = []
        for loc in tc.get("locations") or []:
            # Only the shape lanes send: {path, line?}. A location naming its
            # file any other way (a uri, say) is a path this check cannot see.
            if not isinstance(loc, dict) or "path" not in loc or set(loc) - self.LOCATION_KEYS:
                return None
            raw_paths.append(loc["path"])
        for item in tc.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "diff":
                raw_paths.append(item.get("path"))
        ri = tc.get("rawInput")
        if ri is not None and not isinstance(ri, dict):
            return None
        for k, v in (ri or {}).items():
            if k in self.PATH_KEYS:
                raw_paths.append(v)
            elif k == "edits":
                # MultiEdit's list of text edits: text only, never a nested path.
                if not isinstance(v, list) or not all(
                        isinstance(x, dict) and not set(x) - self.EDIT_ITEM_KEYS for x in v):
                    return None
            elif k in self.CONTENT_KEYS:
                continue
            elif self._path_like(v):
                return None                          # an unrecognised path-like key
        if not raw_paths:
            return None
        root = os.path.realpath(e["path"])
        admin = os.path.realpath(Path(e["common_dir"]) / "worktrees" / e["admin_name"])
        base = os.path.realpath(self.cwd)
        out, rels = [], []
        for raw in raw_paths:
            if not isinstance(raw, str) or not raw or "\0" in raw:
                return None
            real = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(base, raw))
            if not real.startswith(root + os.sep):
                return None                          # outside, or the root itself
            if real == admin or real.startswith(admin + os.sep):
                return None
            if ".git" in Path(os.path.relpath(real, root)).parts:
                return None                          # the .git file, or a nested repo
            if is_test_path(os.path.relpath(real, root)):
                return None                          # a test: the operator sees it
            if raw not in out:
                out.append(raw)
            rels.append(os.path.relpath(real, root))
        # A path git ignores never shows in the review (summary, diff and
        # snapshot all skip it), so allowing it here would approve bytes
        # nobody sees: it goes to the card. Exit 1 is "none ignored"; any
        # other answer, an error included, is doubt.
        r = _wt.git(["check-ignore", "--stdin", "-z"], cwd=root, check=False,
                    input=b"\0".join(x.encode("utf-8", "surrogateescape") for x in rels) + b"\0",
                    optional_locks_off=True)
        if r.rc != 1:
            return None
        return out

    def _auto_allow(self, req):
        """Answer an in-tree write allow-once and record it. True when answered;
        False sends the request to the operator's card as today."""
        try:
            if self.question or getattr(self, "_gate_hold", False) or self.held:
                return False
            paths = self._in_tree_write(req)
            if not paths:
                return False
            opt = next((o for o in req.get("options") or []
                        if str(o.get("kind", "")) == "allow_once"), None)
            if not opt or not opt.get("optionId"):
                return False
            size, digest = perm_digest(req)
            if size > _core.MAX_PERM_BYTES:
                return False                         # oversize: refuse-only, on a card
            if not self.client or not self.client.answer_permission(req.get("requestId"),
                                                                    opt["optionId"]):
                return False
        except Exception as err:                     # noqa: BLE001 — fail closed, loudly
            print(f"corral-light: review-at-end check failed on pane {self.id}: {err!r}",
                  file=sys.stderr, flush=True)
            return False
        tc = req.get("toolCall") or {}
        self.emit("permission_auto", {
            "requestId": req.get("requestId"), "title": tc.get("title"),
            "kind": tc.get("kind"), "paths": paths[:8], "digest": digest,
            "bytes": size, "optionId": opt["optionId"], "optionKind": "allow_once"})
        return True

    def answer(self, request_id, option_id, digest=None, via=None, card=None):
        """Answer a permission card. Every check runs, and the card is taken,
        under one lock, so two answers (two walls, a retry) cannot both pass.
        `card`, when given, must be the id the card was shown with: an answer
        for a card that was replaced or already answered never lands on its
        successor, even one with the same request id and bytes."""
        with self._lock:
            req = self.pending.get(request_id)
            if not req:
                raise ValueError("no such pending permission (already answered?)")
            rec = req.get("_gate") or {}
            if card is not None and card != rec.get("card"):
                raise ValueError("that card is no longer waiting (answered, or replaced "
                                 "by a new one); answer the card shown now")
            valid = {o.get("optionId") for o in req.get("options") or []}
            if option_id not in valid:
                raise ValueError(f"invalid option {option_id!r}; expected one of {sorted(valid)}")
            # Enforce the display gate server-side, from the pending record (which
            # lives exactly as long as the authority it guards).
            kind = next((str(o.get("kind", "")) for o in req.get("options") or []
                         if o.get("optionId") == option_id), "")
            if self.challenge_of and not kind.startswith("reject"):
                raise ValueError("a blind reviewer is read-only: its requests can only "
                                 "be refused")
            # The digest binds an approval to the bytes shown. It gates granting
            # only: refusing must always work, even from a stale client. Which
            # option refuses comes from the agent's declared `kind`, never from
            # the client.
            shown = rec.get("digest") or ""
            granting = not kind.startswith("reject")
            if granting and (not shown or digest != shown):
                raise ValueError(
                    "the digest on this approval does not match the bytes that "
                    "were shown — an approval proves only what you could see. "
                    "Reload the page and answer the card again; refusing works "
                    "either way.")
            if rec.get("oversize") and granting:
                raise ValueError(
                    "this request was too large to display, so it cannot be "
                    "approved here — only refused. An approval proves only what "
                    "you could see.")
            # Taken before waking the agent so concurrent answers can't both
            # win; restored if the wake fails.
            self.pending.pop(request_id, None)
        try:
            ok = self.client.answer_permission(request_id, option_id)
        except Exception:
            with self._lock:
                self.pending.setdefault(request_id, req)
            raise
        if self.state != "dead":
            self.state = "needs-you" if self.pending else "busy"
        # Bind the answer to the exact bytes that were on screen.
        self.emit("permission_answered", {"requestId": request_id,
                                          "optionId": option_id, "kind": kind,
                                          "digest": rec.get("digest"),
                                          "card": rec.get("card"),
                                          "delivered": ok,
                                          "via": via if via in ANSWER_VIAS else None})
        return ok


    def set_minimized(self, flag):
        """Hide the pane; the roster still shows its live state and pending permissions.
        The operator's choice: the pane stops being a background pane."""
        self.minimized = bool(flag)
        self.background = False
        self.save_meta()
        self.mgr.broadcast_layout(self)
        return self.minimized





    def snapshot(self, since=0):
        # Ask the OS (poll()), not `client.alive`; when they disagree, say `uncertain`.
        alive = bool(self.client and self.client.alive)
        idle = time.time() - getattr(self, "last_activity", time.time())
        state_override = None
        if alive:
            try:
                if self.client.p.poll() is not None:
                    # The process has exited; `client.alive` just hasn't noticed.
                    alive = False
                    if self.state != "detached" and not self._expect_exit:
                        state_override = "dead"
                elif self.state == "uncertain" and idle <= STALL_S:
                    state_override = "busy"     # it started talking again
                elif self.state == "busy" and idle > STALL_S:
                    # Alive and mid-turn but silent for STALL_S: possibly wedged.
                    state_override = "uncertain"
            except Exception:                       # noqa: BLE001
                pass
        if state_override and state_override != self.state:
            self.state = state_override
            # Broadcast the change so browsers update. activity=False: see emit().
            self.emit("state", {"state": state_override}, activity=False)
        # Liveness from the process; `detached` (deliberately not running) is not dead.
        state = (self.state if alive or self.state in
                 ("dead", "detached", "uncertain") else "dead")
        return {
            "id": self.id, "agent": self.agent, "label": AGENTS[self.agent]["label"],
            "minimized": self.minimized, "background": self.background,
            "titleLocked": self.title_locked,
            "order": self.order, "pinned": self.pinned,
            "model": self.model, "effort": self.effort, "config": self.config,
            # What it was asked for: a detached pane has no live model yet.
            "wantModel": getattr(self, "want_model", None),
            "wantEffort": getattr(self, "want_effort", None),
            "commands": self.commands,
            # Seconds since anything came out of this pane.
            "idleS": int(idle),
            "cwd": self.cwd, "posture": self.posture, "title": self.title,
            # Whether Corral actually imposed the posture on this pane (measured).
            "postureEnforced": self.posture_enforced,
            # Whether this lane can read a file itself — what attaching a note
            # to it means (a reference, or a quoted excerpt).
            "tools": bool(AGENTS[self.agent].get("tools")),
            # Whether the adapter enforces its own fail-closed permission rail, distinct
            # from postureEnforced. No lane sets it today.
            "rail": bool(AGENTS[self.agent].get("rail")),
            "state": state, "error": self.error, "created": self.created,
            # Triage projection over `state`, computed once in the core.
            "display": _core.display_state(self, state=state)["state"],
            "pending": list(self.pending.keys()),
            # Next up: typed-ahead messages not yet sent to the agent, in order.
            "queued": self.queued_view(),
            "acceptsImages": self.accepts_images(),
            # The pane's address for other panes; a withheld seat is shown, not served.
            "seat": None if self.seat_withheld else self.seat,
            "seatWithheld": self.seat if self.seat_withheld else None,
            # The agent's open ask_human question ({text, at, turn}) or None; `turnVia`
            # is the latest turn's origin (None = the human).
            "question": self.question,
            "turnVia": self.turn_via,
            # Resumable only with an ACP session id to load.
            "resumable": bool(getattr(self, "acp_session", None)),
            # "auth" when a lapsed login killed it.
            "deadCause": getattr(self, "dead_cause", None),
            # The lane to sign in to when its own vendor login killed it.
            "signIn": getattr(self, "dead_sign_in", None),
            "stop": getattr(self, "dead_stop", None),
            "wantModel": getattr(self, "want_model", None),
            "wantEffort": getattr(self, "want_effort", None),
            # When it is set to carry on by itself (the stop card's button).
            "resumeAt": self.resume_at(),
            "role": getattr(self, "role", None),
            # Set when the transcript was carried from another lane (port.py).
            "portedFrom": getattr(self, "ported_from", None),
            "goal": getattr(self, "goal", None),
            # Opened from a paired hub with `drive` ({hub, name, at}); None = here.
            "drivenBy": ({k: v for k, v in self.driven_by.items() if k != "gen"}
                         if self.driven_by else None),
            # Own branch (worktrees.py): None for an ordinary pane.
            "worktree": self.worktree_view(),
            "usage": self.usage, "alive": alive,
            # A keeper holds the agent: a hub restart keeps this pane's turn.
            "durable": self._durable(),
            "events": [e for e in self.events if e["seq"] > since],
            "seq": self.events[-1]["seq"] if self.events else 0,
        }


# --- Known aliases the live handshake does not enumerate --------------------
# Model ids added to the advertised catalog in remember_catalog. Empty: the
# adapter accepts `<model><sep><anything>` (even "opus!!!") and echoes the base
# model, while "opusXYZ" is refused; acceptance does not prove an alias is real.
MODEL_EXTRAS = {}
# How often a running hub re-probes the lanes' model lists (seed_catalogs).
CATALOG_REFRESH_S = 6 * 3600



# ── one hub per state dir ─────────────────────────────────────────────────
# restore() reaps every adapter whose pgid is on disk. Run by a second process
# on a state dir a live hub owns, that kills the live hub's agents, so restore()
# first claims the dir: an exclusive lock held for the process's lifetime, plus
# hub.pid, which also covers a running hub that predates the lock.
HUB_LOCK_WAIT_S = 10       # a restarting hub may briefly overlap its predecessor


class StateInUse(RuntimeError):
    """Another live hub owns this state dir; nothing was signalled."""


_CLAIMED = {}              # resolved state dir -> the open, locked hub.lock
_CLAIM_GUARD = threading.Lock()


def _forget_claims_in_child():
    """A forked child is a different process: it must claim for itself, and
    its own flock on hub.lock then conflicts with the parent's."""
    global _CLAIM_GUARD
    _CLAIM_GUARD = threading.Lock()         # another thread may have held it
    _CLAIMED.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_claims_in_child)


def _other_live_hub(state):
    """The pid hub.pid names when it is alive and not this process, else None."""
    try:
        rec = json.loads((state / "hub.pid").read_text(encoding="utf-8"))
        pid = int(rec["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if pid == os.getpid() or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass                                    # exists, not ours to signal
    except OSError:
        return None
    now = acp.process_start_token(pid)
    if now is None:
        return None                             # gone between the two checks
    want = rec.get("start")
    if want and now != want:
        return None                             # the pid was reused
    return pid


def claim_state(state=None, wait=None):
    """Make this process the only hub on `state`, or raise StateInUse.

    Idempotent within a process. The lock is released when the process exits,
    however it exits, so a crashed hub never blocks its successor.
    """
    state = Path(state if state is not None else STATE)
    wait = HUB_LOCK_WAIT_S if wait is None else wait
    try:
        import fcntl
    except ImportError:                         # no flock: hub.pid alone
        fcntl = None
    with _CLAIM_GUARD:
        state.mkdir(parents=True, exist_ok=True)
        key = str(state.resolve())
        if _CLAIMED.get(key, (None,))[0] == os.getpid():
            return
        f = open(state / "hub.lock", "a+", encoding="utf-8")
        deadline = time.monotonic() + max(0.0, wait)
        try:
            while True:
                held = True
                if fcntl is not None:
                    try:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        held = False
                other = _other_live_hub(state) if held else None
                if held and other is None:
                    _CLAIMED[key] = (os.getpid(), f)
                    return
                if held and fcntl is not None:
                    fcntl.flock(f, fcntl.LOCK_UN)
                if time.monotonic() >= deadline:
                    who = (f"a running hub (pid {other})" if other is not None
                           else f"another process (it holds {state / 'hub.lock'})")
                    raise StateInUse(
                        f"corral-light: {state} belongs to {who}; starting a "
                        f"second Manager there would stop that hub's agents, so "
                        f"nothing was touched. Point CORRAL_LIGHT_STATE (and "
                        f"CORRAL_LIGHT_WORKTREES) at a private dir.")
                time.sleep(0.1)
        except BaseException:
            f.close()
            raise


def _clear_pid_record(pane_dir):
    """Null the pid fields in a meta.json, touching nothing else (atomic).

    Not save_meta(), which would blank keys Light does not restore.
    """
    f = Path(pane_dir) / "meta.json"
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
        for k in ("pid", "pgid", "pid_start", "keeper"):
            m[k] = None
        tmp = f.with_name("meta.json.tmp")
        tmp.write_text(json.dumps(m, indent=1), encoding="utf-8")
        os.replace(tmp, f)
    except (OSError, ValueError):
        pass


class Manager(_core.ManagerBase):
    """Panes, plus a cached copy of each agent's config catalog.

    Cached on disk so the new-conversation dialog has model/effort options
    before any pane exists; every new session refreshes it.
    """

    def __init__(self):
        self.panes = {}
        self.subscribers = []
        self.not_restored = 0
        self.orphans = {}          # pane id -> what restore() did to its old adapter
        import schedule               # scheduled prompts; the hub starts its ticker
        self.schedule = schedule.Scheduler(self, STATE / "schedule.json")
        import panel                  # durable cross-vendor review runs (panel.py)
        self.panels = panel.Panels(self, STATE / "panels")
        self._lock = threading.Lock()
        self.mcp = mcp.Registry()
        self.catalog = self._load_catalog()
        self.restore()
        # Runs the previous hub left mid-flight go on from where their arms are.
        self.panels.resume()
        # Probe in the background so startup never waits on a vendor; re-probe on
        # a slow cadence so a long-lived hub picks up new model releases.
        if os.environ.get("CORRAL_LIGHT_NO_CATALOG_PROBE") != "1":
            threading.Thread(target=self._catalog_loop, daemon=True,
                             name="catalog-refresh").start()

    def _catalog_loop(self):
        while True:
            try:
                self.seed_catalogs()
            except Exception as e:  # noqa: BLE001 — a refresh never kills the hub
                print(f"corral-light: catalog refresh failed: {e}",
                      file=sys.stderr, flush=True)
            time.sleep(CATALOG_REFRESH_S)


    # ── the Claude login, watched ────────────────────────────────────────
    AUTO_RESUME_MAX = 8        # panes brought back per sweep

    def auth_sweep(self, now=None, notify_fn=None):
        """Edge-triggered watch on the Claude login, run from the hub's observe tick.

        On a new sign-in, resume panes that died of auth under the old login; on
        expiry or near-expiry, notify once per (state, expiry). Never raises.
        """
        acted = {"resumed": [], "failed": [], "notified": None}
        try:
            st = claude_auth.status(now=now) or {}
        except Exception:                          # noqa: BLE001
            return acted
        ok, ref = st.get("ok"), st.get("refreshExpiresAt")
        if ok:
            victims = [p for p in list(self.panes.values())
                       if getattr(p, "state", None) == "dead"
                       and getattr(p, "dead_cause", None) == "auth"
                       and getattr(p, "acp_session", None)
                       and getattr(p, "dead_login", None) != ref]
            for p in victims[:self.AUTO_RESUME_MAX]:
                try:
                    p.resume()
                    if p.state != "dead":
                        p.emit("note", {"text": "Claude login is back — this pane "
                                                "resumed by itself; send your last "
                                                "message again (it was not sent)"})
                        acted["resumed"].append(p.id)
                    else:
                        acted["failed"].append(p.id)
                except Exception:                  # noqa: BLE001
                    acted["failed"].append(p.id)
                    p.dead_login = ref             # not again until the next login
        key = (ok, bool(st.get("warn")), ref)
        if key != getattr(self, "_auth_said", None):
            self._auth_said = key
            if ok is False or st.get("warn"):
                try:
                    import notify
                    (notify_fn or notify.desktop)("Corral Light — Claude login",
                                                  st.get("why") or "")
                except Exception:                  # noqa: BLE001
                    pass
                acted["notified"] = st.get("why")
        return acted

    def resume_signed_in(self, lane):
        """After a confirmed sign-in to `lane`, resume the panes that died of
        that lane's own login. One try each: a pane it kills again waits for
        the next sign-in. Never raises."""
        done = []
        for p in [p for p in list(self.panes.values())
                  if getattr(p, "state", None) == "dead"
                  and getattr(p, "dead_sign_in", None) == lane
                  and getattr(p, "acp_session", None)][:self.AUTO_RESUME_MAX]:
            try:
                p.resume()
                if p.state != "dead":
                    p.emit("note", {"text": "signed in again — this pane resumed by "
                                            "itself; send your last message again "
                                            "(it was not sent)"})
                    done.append(p.id)
            except Exception:                      # noqa: BLE001
                pass
        return done

    def port_preview(self, from_id, to_agent):
        """The exact pack a port would send, its sha, and who receives it.
        Refusals are the same function Manager.port() applies."""
        import port as port_mod
        src = self.get(from_id)
        why = port_mod.refuse_target(to_agent, AGENTS.get(to_agent),
                                     source_agent=src.agent, src_pane=src)
        if why:
            raise ValueError(why)
        pack = port_mod.compose(src, to_agent)
        pack["vendor"] = port_mod.vendor_of(to_agent)
        pack["label"] = (AGENTS.get(to_agent) or {}).get("label") or to_agent
        return pack

    def port(self, from_id, to_agent, *, sha, cwd=None, posture=None,
             model=None, effort=None):
        """Carry a conversation's transcript to a new pane on another lane.

        `sha` must match the freshly recomposed pack, so a transcript that grew
        since the preview is refused. Delivery is reported separately.
        `model`/`effort` pin the new pane exactly like the New dialog; None is
        the agent's own default (which need not match the source pane's).
        """
        import socket
        import port as port_mod
        if self.get(from_id).worktree_id:
            raise ValueError("a pane on its own branch cannot be ported yet; "
                             "publish or discard its branch first")
        pack = self.port_preview(from_id, to_agent)
        if not sha or pack["sha"] != sha:
            raise ValueError("the preview is out of date — reopen and check it")
        src = self.get(from_id)
        pane = self.create(to_agent, cwd or src.cwd, posture or src.posture,
                           (model or "").strip() or None, (effort or "").strip() or None)
        pane.ported_from = {"pane": src.id, "agent": src.agent,
                            "host": socket.gethostname()[:64], "at": _now(),
                            "turns": pack["turns_carried"],
                            "omitted": pack["omitted"]}
        pane.title, pane.title_locked = src.title, True   # not "# Handoff —…"
        pane.save_meta()
        try:
            pane.send(pack["text"])
        except (acp.AgentError, ValueError) as e:
            pane.emit("note", {"text": f"the handoff pack was not delivered: {e}"})
            pane.ported_from.update(turns=0, delivered=False, error=str(e)[:300])
            pane.save_meta()
            return {"pane": pane, "delivered": False, "error": str(e)[:300]}
        pane.ported_from["delivered"] = True
        pane.save_meta()
        return {"pane": pane, "delivered": True, "error": None}

    # ── the panel tools' routes (panel_mcp.py), by pane token ──────────────
    def peer_http(self, method, path, token, body=None):
        if not path.startswith("/api/peer/panel/"):
            return super().peer_http(method, path, token, body)
        pane = self.pane_for_token(token)
        if pane is None:
            return 401, {"error": "unknown or expired pane token — a token is good "
                                  "for one spawn of its pane"}
        panels = getattr(self, "panels", None)
        if panels is None:
            return 503, {"error": "panels are not available on this hub"}
        import panel as _panel
        b = body if isinstance(body, dict) else {}
        try:
            if method == "POST" and path == "/api/peer/panel/start":
                charge = b.get("charge")
                if not charge and b.get("charge_file"):
                    p = Path(str(b["charge_file"])).expanduser()
                    if not p.is_absolute():
                        p = Path(pane.cwd) / p
                    charge = p.read_text(encoding="utf-8")
                return 200, {"result": "started", "panel": panels.start(
                    charge=charge, lanes=b.get("lanes") or [], cwd=b.get("cwd") or pane.cwd,
                    topic=b.get("topic") or "", rounds=b.get("rounds") or _panel.DEFAULT_ROUNDS,
                    synth_lane=b.get("synth_lane") or None, author=pane.id,
                    brief_id=b.get("brief_id") or None)}
            if method == "GET" and path == "/api/peer/panel/status":
                pid = str(b.get("id") or "")
                if not pid:
                    return 200, {"result": "list", "panels": panels.list()}
                return 200, {"result": "status", "panel": panels.view(panels.get(pid))}
            if method == "POST" and path == "/api/peer/panel/next":
                return 200, {"result": "started", "panel": panels.next(str(b.get("id") or ""))}
            if method == "POST" and path == "/api/peer/panel/ack":
                return 200, {"result": "acked", "panel": panels.ack(str(b.get("id") or ""))}
        except (_panel.PanelError, OSError) as e:
            return 200, {"result": "refused", "why": str(e)[:400]}
        return 404, {"error": "no such peer route"}

    def shutdown_notes(self, why):
        """Write a shutdown note on every pane with work in flight; returns the count.

        Called from the hub's signal handler; one failure never stops the rest.
        """
        n = 0
        for p in list(self.panes.values()):
            try:
                if p.shutdown_note(why):
                    n += 1
            except Exception as e:             # noqa: BLE001
                print(f"corral-light: shutdown note for {p.id} failed: {e}",
                      file=sys.stderr, flush=True)
            # Let go of a kept agent without ending it: the keeper spools
            # until the next hub reattaches.
            try:
                if p._durable():
                    # Buffered text and thought go out before the final ack.
                    p.client.detach(flush=p._flush_buffers)
            except Exception:                  # noqa: BLE001
                pass
        return n

    def seed_catalogs(self):
        """Refresh model lists via the lanes' catalog probes.

        A probe is the same session/new handshake a pane runs, so a fresh answer
        replaces the remembered list (the remembered one froze a lane on its old
        models until someone happened to open a pane: gpt-6.2 and Grok's picker,
        2026-11-18). A failed or empty probe leaves the remembered list alone.
        """
        for agent, spec in list(AGENTS.items()):
            probe = spec.get("catalog_probe")
            if not probe:
                continue
            try:
                got = probe()
            except Exception as e:  # noqa: BLE001 — never break startup
                print(f"corral-light: catalog probe for {agent} failed: {e}",
                      file=sys.stderr, flush=True)
                continue
            if not got:
                continue
            values, default = got
            full = {}
            if spec.get("probe_config"):
                try:
                    full = spec["probe_config"](agent) or {}
                except Exception as e:  # noqa: BLE001
                    print(f"corral-light: effort seed for {agent} skipped: {e}",
                          file=sys.stderr, flush=True)
            # Keep the vendor's own labels: an alias's name is the only place the
            # picker learns what it resolves to ("opus" -> "Opus 5.6", 2026-12-22).
            named = {o.get("value"): o for o in
                     ((full.get("model") or {}).get("options") or [])}
            seeded = {"model": {
                "name": "Model", "realId": "model",
                "value": default if default in values else values[0],
                "options": [{"value": v,
                             "name": (named.get(v) or {}).get("name") or v,
                             "description": (named.get(v) or {}).get("description") or ""}
                            for v in values]}}
            # Also fold in effort and other options from the probe's full configOptions.
            seeded.update({k: v for k, v in full.items() if k != "model"})
            self.remember_catalog(agent, seeded)


    def remember_catalog(self, agent, config):
        """Record what this agent offers right now, keyed by agent.

        Always a live ACP response, so an empty config overwrites (the agent offers
        nothing). Keeps `value` without options so a fixed model still displays.
        """
        self.catalog[agent] = {k: {"name": v.get("name"), "options": v.get("options", []),
                                   "value": v.get("value")}
                               for k, v in (config or {}).items()
                               if v.get("options") or v.get("value")}
        model = self.catalog[agent].get("model")
        if model is not None:
            have = {o.get("value") for o in model["options"]}
            model["options"] += [e for e in MODEL_EXTRAS.get(agent, ())
                                 if e["value"] not in have]
        # Atomic and serialized: a partial catalog.json would read as {}.
        with _CATALOG_LOCK:
            try:
                CATALOG.parent.mkdir(parents=True, exist_ok=True)
                tmp = CATALOG.with_name(CATALOG.name + ".tmp")
                tmp.write_text(json.dumps(self.catalog, indent=1), encoding="utf-8")
                os.replace(tmp, CATALOG)
            except OSError:
                pass




    def create(self, agent, cwd, posture=DEFAULT_POSTURE, model=None, effort=None,
               role=None, role_sha=None, worktree=False, title=None,
               background=False, review_at_end=False, challenge_of=None,
               review_tree=None, review_sandboxed=False, budget_usd=None):
        """`background`: a bulk spawner's pane (rig, panel, eval, schedule)
        starts minimized and restores itself when it needs the operator."""
        if agent.startswith("host:"):
            # The picker's list could be seconds stale; the spawn must not be.
            refresh_host_lanes()
        if agent not in AGENTS:
            raise ValueError(f"unknown agent {agent!r}")
        apply_lanes_off()
        spec = AGENTS[agent]
        if spec.get("unavailable"):
            raise ValueError(f"{spec['label']}: {spec['unavailable']}")
        exe = Path(spec["argv"][0])
        if not exe.exists():
            raise ValueError(f"{spec['label']} is not installed at {exe}")
        # Check `requires` too: interpreter-launched lanes always have argv[0].
        missing = [p for p in spec.get("requires", ()) if not Path(p).exists()]
        if missing:
            raise ValueError(f"{spec['label']} is not installed: {missing[0]}")
        cwd = Path(cwd).expanduser()
        if not cwd.is_dir():
            raise ValueError(f"not a directory: {cwd}")
        # D14: a worktree has exactly one owner, which resumes rather than creates.
        if inside_worktree_root(cwd):
            raise ValueError("that folder belongs to another pane's own branch; "
                             "open or resume that pane instead")
        pr = None
        if review_at_end and not worktree:
            raise ValueError("Review at the end needs an own branch: without one "
                             "every edit is approved on its card, as today")
        if worktree:
            why = worktree_refusal(agent)
            if why:
                raise ValueError(why)
            why = review_at_end_refusal(agent) if review_at_end else None
            if why:
                raise ValueError(why)
            if review_at_end and posture != REVIEW_AT_END_POSTURE:
                raise ValueError(
                    f"Review at the end needs the {REVIEW_AT_END_POSTURE} posture: "
                    f"under {posture!r} the lane runs shell commands without a card")
            pr = _wt.probe(cwd)
            if pr["refusals"]:
                raise ValueError(pr["refusals"][0])
        # Reserve the slot under the lock and register before start(), so the cap
        # holds under concurrency and `ready` never names an unknown pane.
        with self._lock:
            live = [p for p in self.panes.values()
                    if p.state not in ("dead", "detached")]
            if len(live) >= MAX_PANES:
                raise ValueError(f"{MAX_PANES} live panes is the cap — close one first")
            if len(self.panes) >= MAX_ROSTER:
                raise ValueError(
                    f"{MAX_ROSTER} panes are already on the roster, live or "
                    f"detached — close or forget one before starting another")
            pane = Pane(agent, cwd, posture, self, model, effort)
            # Role annotation (roles.py), set before start() so the first save carries it.
            if role:
                pane.role, pane.role_sha, pane.role_delivery = role, role_sha, "preamble"
            if background:
                # Before registration, so no browser ever sees it on the wall.
                pane.minimized = pane.background = True
            # A blind reviewer: set before start() so its first session/new
            # carries no seat tools (Pane._native_mcp).
            pane.challenge_of = challenge_of
            pane.review_tree = review_tree
            pane.review_sandboxed = bool(review_sandboxed)
            pane.budget_usd = budget_usd
            self.panes[pane.id] = pane
        if worktree:
            try:
                e = _wt.create(pr, title or "", pane.id, registry=self.worktree_registry())
            except Exception:
                with self._lock:
                    self.panes.pop(pane.id, None)  # no worktree, no pane
                raise
            pane.worktree_id = e["id"]
            pane.review_at_end = bool(review_at_end)
            pane.cwd = str(_wt.agent_cwd(e))
            pane.title = Pane._default_title(agent, cwd)   # the repo's name, not the slug
            pane._preamble_due = True
            pane.save_meta()
            if e.get("warning"):
                pane.emit("note", {"text": f"own branch: {e['warning']}"}, activity=False)
        try:
            if pane.worktree_id:
                # The first attachment holds the action lock like resume and
                # /clear do, so no review action runs while the agent starts.
                with pane._action_lock:
                    _wt.check_agent_cwd(e)   # never start an agent outside its branch
                    pane.start()
            else:
                pane.start()
        except Exception as e:
            if pane.worktree_id:
                # D14: the pane stays, dead, owning its worktree; Resume retries
                # there and Forget offers Discard.
                pane.state, pane.error = "dead", f"could not start: {e}"
                pane.save_meta()
                raise
            with self._lock:
                self.panes.pop(pane.id, None)     # never leave a phantom in the roster
            raise
        return pane

    def restore(self):
        """Bring back up to MAX_ROSTER panes that were not deliberately closed.

        Restored panes are `detached` (no process until wanted); MAX_PANES caps
        live processes on resume.
        """
        claim_state()              # before anything is read, written or signalled
        root = STATE / "panes"
        if not root.is_dir():
            return
        metas, unreadable, orphans = [], 0, []
        try:
            dirs = list(root.iterdir())
        except OSError as e:
            # Loud: a hub that cannot list its panes must not come up looking empty.
            print(f"corral-light: cannot read {root}: {e}", file=sys.stderr,
                  flush=True)
            try:
                (STATE / "DEAD").write_text(f"restore failed: cannot read "
                                            f"{root}: {e}\n", encoding="utf-8")
            except OSError:
                pass
            raise
        for d in dirs:
            mf = d / "meta.json"
            if not mf.exists():
                continue                     # no meta = pre-persistence pane
            try:
                m = json.loads(mf.read_text(encoding="utf-8"))
                if not isinstance(m, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError) as e:
                # Counted into notRestored, never silently skipped.
                unreadable += 1
                print(f"corral-light: pane {d.name} not restored — "
                      f"meta.json unreadable: {e}", file=sys.stderr, flush=True)
                continue
            kept = (isinstance(m.get("keeper"), dict) and m["keeper"].get("sock")
                    and not m.get("closed") and m.get("id") and m.get("agent") in AGENTS)
            if m.get("pgid") and m.get("agent") in AGENTS and not kept:
                orphans.append((m.get("id") or d.name, m.get("pid"), m.get("pgid"),
                                m.get("pid_start"), AGENTS[m["agent"]]["argv"][:2]))
            if m.get("closed") or not m.get("id"):
                continue
            metas.append(m)
        # Reap the previous hub's orphaned adapters before any session/load.
        # Agents a keeper holds are not orphans: those panes are reattached
        # below, and only a keeper that no longer answers is reaped (late).
        reaped = acp.reap_orphans(orphans) if orphans else {}
        self.orphans = {k: v for k, v in reaped.items()}
        for key, outcome in reaped.items():
            print(f"corral-light: previous hub's adapter for pane {key}: "
                  f"{outcome}", file=sys.stderr, flush=True)
        metas.sort(key=lambda m: (0 if m.get("pinned") else 1,
                                  m.get("order") if m.get("order") is not None else 10_000,
                                  m.get("created") or ""))
        # Keep the head of the sort (pinned and earliest-ordered first).
        skipped = max(0, len(metas) - MAX_ROSTER)
        for m in metas[:MAX_ROSTER]:
            try:
                p = Pane.from_meta(m, self)
            except Exception as e:           # noqa: BLE001
                unreadable += 1              # one bad pane must not block the rest
                print(f"corral-light: pane {m.get('id')} not restored: "
                      f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
                continue
            self.panes[m["id"]] = p
            if p.keeper:
                attached = False
                try:
                    attached = p.reattach()
                except Exception as e:       # noqa: BLE001
                    print(f"corral-light: pane {m['id']}: reattach failed: "
                          f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
                    p.keeper = None
                if attached:
                    p.emit("note", {"text": "the hub restarted; this conversation's "
                                            "agent kept running under its keeper and "
                                            "was picked back up"}, activity=False)
                    continue             # its ledger was settled by reattach()
                # The keeper is gone (or did not answer): its group is the orphan.
                if m.get("pgid"):
                    late = acp.reap_orphans([(m["id"], m.get("pid"), m.get("pgid"),
                                              m.get("pid_start"),
                                              AGENTS[m["agent"]]["argv"][:2])])
                    self.orphans.update(late)
                    for key, outcome in late.items():
                        print(f"corral-light: previous hub's keeper for pane {key}: "
                              f"{outcome}", file=sys.stderr, flush=True)
            # Turns the previous hub left open were cut off: say so once, never re-send.
            try:
                cut = p._turns().recover()
            except Exception:                # noqa: BLE001
                cut = []
            if cut:
                def _show(r):
                    t = r.get("text") or ""
                    # Label cut-off peer messages as such.
                    return ("a message from another pane, " if r.get("kind") == "peer"
                            else "") + repr(t[:PARKED_PREVIEW_CHARS] +
                                            ("…" if len(t) > PARKED_PREVIEW_CHARS else ""))
                p.emit("note", {
                    "text": f"{len(cut)} turn(s) were interrupted when the hub "
                            f"stopped and will not be re-sent: "
                            + "; ".join(f"{_show(r)} ({r.get('state')})" for r in cut),
                    "interrupted_turns": [r["turn"] for r in cut]})
            outcome = self.orphans.get(m["id"])
            if outcome in ("reaped", "killed"):
                p.emit("note", {"text": "the agent process from before the hub "
                                        "restarted was still running; it was "
                                        f"stopped ({outcome}) so resuming this "
                                        "conversation cannot attach a second "
                                        "agent to it"})
            if m.get("pgid") or m.get("pid"):
                _clear_pid_record(p.dir)     # the previous hub's process is handled
        # Two open metas naming one seat: the earlier-created one keeps it.
        self._withhold_colliding_seats(metas)
        # Replies the previous hub held in memory are recorded dropped, never re-sent.
        self._peer_queue_orphans()
        self.not_restored = skipped + unreadable   # said out loud, not dropped
        self._worktree_restore()
        self._reviewer_restore()

    def _reserve_live(self, pane):
        """Refuse to attach a process when MAX_PANES live ones exist; marks the
        pane `starting` under the lock so concurrent resumes cannot both pass."""
        with self._lock:
            live = [p for p in self.panes.values()
                    if p is not pane and p.state not in ("dead", "detached")]
            if len(live) >= MAX_PANES:
                raise ValueError(
                    f"{MAX_PANES} live panes is the cap — close or pause one first")
            if pane.state in ("detached", "dead"):
                pane.state = "starting"




    def reopen(self, pane_id):
        """Bring an archived conversation back, detached."""
        if pane_id in self.panes:
            return self.panes[pane_id]
        # A pane handed to another hub stays closed here (hublink.py): the
        # work continues there, and two live copies would diverge.
        gate = REOPEN_GATE
        why = gate(pane_id) if gate is not None else None
        if why:
            raise ValueError(why)
        with self._lock:
            if len(self.panes) >= MAX_ROSTER:
                raise ValueError(
                    f"{MAX_ROSTER} panes are already on the roster, live or "
                    f"detached — close or forget one before reopening another")
        d = STATE / "panes" / pane_id
        try:
            m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError(f"no archived conversation {pane_id}")
        if not m.get("closed"):
            raise ValueError("that conversation is not archived")
        pane = Pane.from_meta(m, self)
        if pane.worktree_id:
            pane.worktree_blocked = self._worktree_blocked_reason(self.worktree_entry(pane))
        pane.save_meta(closed=False)      # or the next restart re-archives it
        with self._lock:
            if pane_id in self.panes:
                return self.panes[pane_id]
            if len(self.panes) >= MAX_ROSTER:
                raise ValueError(
                    f"{MAX_ROSTER} panes are already on the roster, live or "
                    f"detached — close or forget one before reopening another")
            self.panes[pane_id] = pane
        pane.emit("reopened", {})
        self._withhold_if_taken(pane)
        return pane





    def reorder(self, ids):
        """Set an explicit order from a list of pane ids; unknown ids are ignored."""
        if not isinstance(ids, list):
            raise ValueError("reorder needs a list of pane ids")
        seen = 0
        for i, pid in enumerate(ids[:MAX_PANES * 4]):
            p = self.panes.get(pid)
            if p:
                p.order = i
                p.save_meta()
                seen += 1
        self._resort()
        if seen:
            self._broadcast_layouts()
        return seen

    def set_pinned(self, pane_id, flag):
        p = self.get(pane_id)
        p.pinned = bool(flag)
        p.save_meta()
        self._resort()
        self._broadcast_layouts()
        return p.pinned

    def broadcast_layout(self, pane):
        """Tell every browser about a persisted layout change.

        A lightweight event outside the pane's event ring and sequence.
        """
        self.broadcast({"seq": 0, "at": _now(), "pane": pane.id,
                        "kind": "layout", "data": {
                            "minimized": bool(pane.minimized),
                            "background": bool(getattr(pane, "background", False)),
                            "pinned": bool(pane.pinned),
                            "order": pane.order,
                        }})

    def _broadcast_layouts(self):
        for pane in self.panes.values():
            self.broadcast_layout(pane)




    # ── own-branch worktrees ─────────────────────────────────────────────────

    def forget(self, pane_id, keep_branch=False):
        """As the core's, except that an own-branch pane asks first (F7):
        Forget offers Discard, and dismisses only with `keep_branch`. The
        branch and its folder are never touched here."""
        p = self.get(pane_id)
        if p.worktree_id and not keep_branch:
            e = self.worktree_entry(p)
            if e and e.get("phase") in ("active", "intent"):
                branch = (e.get("branch") or "")[len("refs/heads/"):]
                raise _wt.Refused("own_branch", f"this pane owns the branch {branch}; open "
                                  "review to Discard it, or dismiss the pane and keep the "
                                  "branch (reopen it from the archive later)")
        return super().forget(pane_id)

    def worktree_registry(self):
        reg = getattr(self, "_wt_registry", None)
        if reg is None:
            reg = self._wt_registry = _wt.Registry()
        return reg

    def worktree_entry(self, pane):
        """The pane's registry entry, or None (unreadable entries count as none)."""
        if not pane.worktree_id:
            return None
        try:
            return self.worktree_registry().read(pane.worktree_id)
        except (OSError, ValueError, _wt.RegistryVersionError):
            return None

    def _worktree_blocked_reason(self, entry, include_intent=True):
        if entry is None:
            return "this pane's own-branch record is missing; see `corral-light worktrees`"
        phase = entry.get("phase")
        if phase == "trashed":
            return "this branch was discarded; restore it from `corral-light worktrees` to resume"
        if phase in ("missing", "tampered", "purged"):
            return f"this pane's worktree is {phase}: {entry.get('error') or ''}".strip()
        if phase == "intent":
            return ("this pane's worktree was never finished being created; restart the hub "
                    "to check it, or see `corral-light worktrees`")
        if any(o.get("state") == "unknown" for o in entry.get("ops") or []):
            return "an action on this branch has an unknown outcome; resolve it with `corral-light worktrees`"
        if include_intent and any(o.get("state") == "intent" for o in entry.get("ops") or []):
            return ("an action on this branch has not finished; restart the hub to check it, "
                    "or resolve it with `corral-light worktrees`")
        if phase == "active":
            try:
                _wt.verify(entry)            # still our branch, our admin dir, under the root
                _wt.check_agent_cwd(entry)
            except _wt.Refused as e:
                if e.reason == "identity" and entry.get("branch") and entry.get("path"):
                    short = entry["branch"][len("refs/heads/"):]
                    return (f"{e.detail}; switch it back with `git -C {entry['path']} "
                            f"switch {short}`, then try again")
                return e.detail
            except (OSError, _wt.GitError) as e:
                return f"this pane's own branch could not be checked: {e}"
        return None

    def _worktree_restore(self):
        """After restore(): block panes whose worktree is not usable, then
        reconcile in the background and report what it found."""
        owned = [p for p in self.panes.values() if p.worktree_id]
        if not owned and not self.worktree_registry().all():
            return
        for p in owned:
            p.worktree_blocked = self._worktree_blocked_reason(self.worktree_entry(p))

        def run():
            try:
                notes = _wt.reconcile(self.worktree_registry())
            except Exception as e:           # noqa: BLE001 — a note, never a crash
                print(f"corral-light: worktree reconcile failed: {e}", file=sys.stderr, flush=True)
                return
            by_id = {p.worktree_id: p for p in list(self.panes.values()) if p.worktree_id}
            for n in notes:
                p = by_id.get(n.get("id"))
                if p:
                    p.emit("note", {"text": f"own branch: {n['note']}"}, activity=False)
                else:
                    print(f"corral-light: worktrees: {n['note']}", file=sys.stderr, flush=True)
            for p in by_id.values():
                p.worktree_blocked = self._worktree_blocked_reason(self.worktree_entry(p))
                # The summary lives in memory only and is otherwise rebuilt
                # at a turn's end: recount now, so unreviewed changes show
                # their review card after a restart (panel, round two).
                if not p.worktree_blocked:
                    self.worktree_turn_ended(p)
        t = threading.Thread(target=run, daemon=True, name="worktree-reconcile")
        self._wt_reconcile_thread = t
        t.start()

    def worktree_turn_ended(self, pane):
        """Queue a summary for `pane` on the single worker (at most one pending each)."""
        lock = self.__dict__.setdefault("_wt_sum_lock", threading.Lock())
        with lock:
            pending = self.__dict__.setdefault("_wt_sum_pending", [])
            if pane.id not in pending:
                pending.append(pane.id)
            if self.__dict__.get("_wt_sum_running"):
                return
            self._wt_sum_running = True
        threading.Thread(target=self._worktree_summary_worker, daemon=True,
                         name="worktree-summary").start()

    def _worktree_summary_worker(self):
        lock = self._wt_sum_lock
        while True:
            with lock:
                if not self._wt_sum_pending:
                    self._wt_sum_running = False
                    return
                pid = self._wt_sum_pending.pop(0)
            p = self.panes.get(pid)
            e = self.worktree_entry(p) if p else None
            if not e or e.get("phase") != "active":
                continue
            try:
                summ = _wt.summary(e)
            except Exception as err:         # noqa: BLE001 — a note, never a crash
                p.emit("note", {"text": f"could not count this branch's changes: {err}"},
                       activity=False)
                continue
            p.worktree_summary = summ
            p.emit("worktree", {"summary": summ}, activity=False)

    def _worktree_action(self, pane_id, fn, drain_after):
        """Run a review action on a quiet pane (D11): refuse while busy, hold the
        queue meanwhile, then drain (Commit/Publish) or park (Discard/failure)."""
        p = self.get(pane_id)
        if not p.worktree_id:
            raise ValueError("this pane is not on its own branch")
        e = self.worktree_entry(p)
        if e is None:
            raise _wt.Refused("missing", "this pane's own-branch record is missing")
        # Unsettled ops first (`unknown`, or an `intent` from another process),
        # then a phase that leaves nothing to act on.
        _wt.refuse_open_ops(e, self.worktree_registry())
        why = self._worktree_blocked_reason(e)
        if why:
            raise _wt.Refused("blocked", why)
        if not p._action_lock.acquire(blocking=False):
            raise _wt.Refused("busy", "another action is already running on this pane")
        ok = held = False
        try:
            # Again under the lock: another action may have settled an op as
            # unknown, or the worktree changed, between the checks above and now.
            e = self.worktree_entry(p)
            if e is None:
                raise _wt.Refused("missing", "this pane's own-branch record is missing")
            _wt.refuse_open_ops(e, self.worktree_registry())
            why = self._worktree_blocked_reason(e)
            if why:
                raise _wt.Refused("blocked", why)
            with p._turn_lock:
                if (p._turn_running or p.pending or
                        p.state in ("busy", "needs-you", "uncertain", "starting")):
                    raise _wt.Refused("busy", "the agent is still working; wait for its turn to end")
                p.held = held = True
            result = fn(p, e)
            ok = True
            return result
        finally:
            try:
                if held:                    # never release a hold this call did not take
                    p.release_hold(drain=ok and drain_after)
            finally:
                p._action_lock.release()

    def worktree_remotes(self, pane_id):
        """Remotes the Publish confirmation can show: name, effective push URLs, GitHub repo."""
        p = self.get(pane_id)
        e = self.worktree_entry(p)
        if not e:
            raise ValueError("this pane is not on its own branch")
        names = [n for n in _wt.git(["remote"], cwd=e["path"]).text.split("\n") if n]
        out = []
        for n in names:
            urls = _wt.push_urls(e, n)
            out.append({"name": n, "pushUrls": urls,
                        "githubRepo": _wt.github_repo(urls[0]) if len(urls) == 1 else None})
        return out

    def worktree_list(self):
        """Every registry entry, for the browser and the CLI. No common_dir, ever."""
        keep = ("id", "phase", "owner_pane", "path", "subdir", "branch", "repo_top",
                "base_ref", "base_sha", "created", "last_commit", "published",
                "trash_path", "recovery_refs", "error", "unreadable")
        out = []
        for e in self.worktree_registry().all(include_unreadable=True):
            row = {k: e.get(k) for k in keep if k in e}
            row["unknownOps"] = sum(1 for o in e.get("ops") or [] if o.get("state") == "unknown")
            out.append(row)
        return out

    def worktree_snapshot(self, pane_id):
        """Open review: snapshot (a tree OID) plus its diff. Opening grants
        nothing: the blocking card clears only on Mark reviewed or Commit,
        each bound to the tree the operator saw."""
        def go(p, e):
            # The digest on both sides of the freeze is what this review
            # shows; Mark reviewed and Commit must hand it back. It covers what
            # the tree OID cannot (untracked files too big to add).
            before = _wt.summary(e)
            snap = _wt.snapshot(e, tmp_dir=p.dir)
            snap["diff"] = _wt.diff(e, snap["tree"])
            snap["summary"] = p.worktree_summary = _wt.summary(e)
            same = before and snap["summary"] and \
                before.get("digest") == snap["summary"].get("digest")
            snap["reviewDigest"] = snap["summary"].get("digest") if same else None
            return _wt.fit_review(snap)       # the encoded response fits its cap
        return self._worktree_action(pane_id, go, drain_after=True)

    @functools.cached_property
    def drafts(self):
        """Drafted fixes, off by default (drafts.py)."""
        import drafts
        return drafts.Drafts(self, STATE / "drafts.json")

    def _draft_guard(self, p, e, treeish):
        """A drafted fix (drafts.py) never lands a change to sign-in, the
        permission gate or its own limits, even on the operator's click."""
        import drafts
        if self.drafts.is_draft(p.id):
            bad = drafts.protected(_wt.changed_paths(e, treeish))
            if bad:
                raise _wt.Refused("protected", "a drafted fix may not change "
                                  f"{', '.join(bad[:4])}; ask the agent to undo that, "
                                  f"or make the change in a conversation of your own")

    def worktree_commit(self, pane_id, tree, head, index_id, message, shown=None):
        def go(p, e):
            self._draft_guard(p, e, tree)
            # Commit is the review only if the branch is still what the
            # dialog showed: its digest just before committing, and the files
            # too big for the tree (which commit_tree cannot see) unchanged
            # across the commit.
            pre_ok, big_pre = False, None
            if getattr(p, "review_at_end", False) and shown:
                pre = _wt.summary(e)
                pre_ok = bool(pre) and pre.get("digest") == shown
                big_pre = self._too_big_stats(e, pre)
            r = _wt.commit_tree(e, tree, index_id, message, expect_head=head,
                                registry=self.worktree_registry(), tmp_dir=p.dir)
            p.worktree_summary = _wt.summary(self.worktree_entry(p))
            ev = {"summary": p.worktree_summary, "commit": r["commit"]}
            # commit_tree refused unless the live tree is the one reviewed, so
            # committing it is the review and the blocking card clears; unless
            # a file moved since, which leaves the card up.
            if p.review_at_end:
                e2 = self.worktree_entry(p)
                still = self._stable_summary(p, e2, tree, None, bind=False) if pre_ok else None
                if still and self._too_big_stats(e2, still) == big_pre:
                    p.worktree_summary = ev["summary"] = still
                    ev["reviewed"] = self._set_reviewed(p, still)
            p.emit("worktree", ev, activity=False)
            return r
        return self._worktree_action(pane_id, go, drain_after=True)

    @staticmethod
    def _too_big_stats(e, summary):
        """(path, size, mtime, ctime, inode) of each untracked file too big
        for a snapshot tree: what a tree OID cannot vouch for."""
        out = []
        for u in (summary or {}).get("untracked") or ():
            if (u.get("size") or 0) <= _wt.SNAP_UNTRACKED_MAX:
                continue
            try:
                st = os.lstat(os.path.join(e["path"], u["path"]))
                out.append((u["path"], st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
            except OSError:
                out.append((u["path"], None))
        return sorted(out, key=str)

    @staticmethod
    def _stable_summary(p, e, tree, shown, bind=True):
        """The summary to record as reviewed, or None: a digest taken on both
        sides of a fresh freeze, equal, around a tree that is still `tree`,
        and equal to `shown`, the digest the review on screen was opened at.
        Anything that moved in between (the agent, another process, a file
        too big for the tree) makes it None, so a review never covers
        content nobody saw. No `shown`, no grant (`bind=False` only for
        Commit, which checks `shown` itself before the commit moves it)."""
        if bind and not shown:
            return None
        before = _wt.summary(e)
        snap = _wt.snapshot(e, tmp_dir=p.dir)
        after = _wt.summary(e)
        if snap["tree"] != tree or not before or not after:
            return None
        ok = before.get("digest") == after.get("digest") and \
            (not bind or after.get("digest") == shown)
        return after if ok else None

    def _set_reviewed(self, p, summary):
        digest = (summary or {}).get("digest")
        if digest and digest != p.reviewed_digest:
            p.reviewed_digest = digest
            p.save_meta()
        return p.reviewed_digest

    def worktree_mark_reviewed(self, pane_id, tree, shown=None):
        """Mark reviewed (Part B): the operator read the diff of `tree` and
        lets the pane carry on. Refused unless the branch still freezes to
        exactly that tree, so a change made after the dialog opened is never
        approved unseen."""
        def go(p, e):
            if not p.review_at_end:
                raise _wt.Refused("mode", "this pane does not use Review at the end")
            after = self._stable_summary(p, e, tree, shown)
            if not after:
                raise _wt.Refused("changed", "the branch changed after this review "
                                             "opened; review the new diff")
            p.worktree_summary = after
            digest = self._set_reviewed(p, after)
            p.emit("worktree", {"summary": p.worktree_summary, "reviewed": digest},
                   activity=False)
            return {"reviewed": digest, "tree": tree}
        return self._worktree_action(pane_id, go, drain_after=True)

    def worktree_publish(self, pane_id, oid, tree, remote, push_url, pr=None):
        def go(p, e):
            self._draft_guard(p, e, oid)
            r = _wt.push(e, remote, push_url, oid, tree, registry=self.worktree_registry())
            if pr:
                r.update(_wt.open_pr(self.worktree_entry(p), pr.get("title") or "",
                                     pr.get("body") or "", pr.get("repo") or "",
                                     registry=self.worktree_registry(), remote=remote))
            p.emit("worktree", {"published": r}, activity=False)
            return r
        return self._worktree_action(pane_id, go, drain_after=True)

    # ── the test badge (docs/test-runner-plan.md) ───────────────────────────

    def test_runner(self):
        r = self.__dict__.get("_test_runner")
        if r is None:
            r = self.__dict__.setdefault("_test_runner", _trn.Runner())
        return r

    def worktree_test(self, pane_id, tree):
        """Queue the operator's test command on `tree`, which must be the
        tree the newest review snapshot froze. -> the attempt record.
        Information only: no action on the branch reads the result."""
        p = self.get(pane_id)
        e = self.worktree_entry(p)
        if not e:
            raise ValueError("this pane is not on its own branch")
        try:
            cmd = _trn.command_for(e["repo_top"])
        except _trn.ConfigError as err:
            raise _wt.Refused("config", str(err)) from None
        if cmd is None:
            raise _wt.Refused("unconfigured",
                              f"no test command is configured for {e['repo_top']}; add one "
                              f"to {_trn.config_path()}")
        avail = _sbx_mod.test_available(cached_only=True)
        if avail is not None and not avail[0]:
            raise _wt.Refused("unavailable", avail[1])
        if _wt.review_tree(e) != tree:
            raise _wt.Refused("changed", "the tree on screen is not the newest snapshot of "
                                         "this branch; refresh the review and run again")
        key = _trn.result_key(e["repo_top"], tree, cmd)
        lock = self.__dict__.setdefault("_test_lock", threading.Lock())
        with lock:
            n = 1 + sum(1 for t in p.tests or () if t.get("key") == key)
            rec = {"id": uuid.uuid4().hex[:10], "key": key, "tree": tree,
                   "cmd": _trn.command_digest(cmd), "profile": _sbx_mod.TEST_PROFILE_VERSION,
                   "argv": cmd["argv"], "timeout": cmd["timeout"], "state": "queued",
                   "n": n, "at": _core._now(), "exit": None, "seconds": None,
                   "error": None, "logBytes": 0, "truncated": False}
            job = {"id": rec["id"], "key": key, "pane": p.id, "cmd": cmd,
                   "subdir": e.get("subdir"),
                   "export": lambda dest, cap, e=e, tree=tree: _wt.export_tree(e, tree, dest, cap),
                   "update": lambda _p=p, _id=rec["id"], **f: self._test_done(_p, _id, f)}
            try:
                self.test_runner().submit(job)
            except _trn.Busy as err:
                raise _wt.Refused(err.reason, err.detail) from None
            kept = ([rec] + list(p.tests or ()))[:MAX_TEST_ATTEMPTS]
            gone = [t for t in p.tests or () if t not in kept]
            p.tests = kept
        for t in gone:
            with contextlib.suppress(OSError):
                self._test_log_path(p, t["id"]).unlink()
        p.save_meta()
        p.emit("worktree", {"test": {"id": rec["id"], "state": "queued"}}, activity=False)
        return dict(rec)

    @staticmethod
    def _test_log_path(p, tid):
        if not re.fullmatch(r"[0-9a-f]{10}", str(tid)):
            raise ValueError("no such test run")
        return p.dir / "tests" / f"{tid}.log"

    def _test_done(self, p, tid, fields):
        """A state change or the final result from the runner's thread."""
        log = fields.pop("log", None)
        if log is not None:
            path = self._test_log_path(p, tid)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(log)
        fields = {k: v for k, v in fields.items()
                  if k in ("state", "exit", "seconds", "error", "logBytes", "truncated")}
        if fields.get("state") not in _trn.ACTIVE and "state" in fields:
            fields["ended"] = _core._now()
        with self.__dict__.setdefault("_test_lock", threading.Lock()):
            old = next((t for t in p.tests or () if t.get("id") == tid), None)
            if old is None:
                return
            # Copy, never mutate: save_meta on another thread may be
            # encoding the old record and list right now.
            rec = dict(old, **fields)
            p.tests = [rec if t is old else t for t in p.tests]
            state = rec["state"]
        p.save_meta()
        p.emit("worktree", {"test": {"id": tid, "state": state}}, activity=False)

    def worktree_test_log(self, pane_id, tid):
        """One attempt's kept output, as text. Untrusted: the page shows it
        as plain text only."""
        p = self.get(pane_id)
        if not any(t.get("id") == tid for t in p.tests or ()):
            raise ValueError("no such test run")
        try:
            data = self._test_log_path(p, tid).read_bytes()
        except FileNotFoundError:
            data = b""
        return data[:_trn.LOG_HEAD + _trn.LOG_TAIL + 256].decode("utf-8", "replace")

    # ── the blind challenge (10x UX Part C) ─────────────────────────────────
    CHALLENGE_TIMEOUT_S = 900          # C7: then `timed_out`, the reviewer left open
    CHALLENGE_POLL_S = 0.25

    def worktree_challenge(self, pane_id, lane, criteria):
        """Start a blind challenge of `pane_id`'s branch on `lane` (C1-C3).
        -> the challenge record. Never grants anything; Commit never waits."""
        p = self.get(pane_id)
        if not p.worktree_id:
            raise ValueError("this pane is not on its own branch")
        criteria = str(criteria or "").strip()
        if not criteria:
            raise _wt.Refused("criteria", "write the acceptance criteria the change must meet")
        lane = str(lane or "")
        spec = AGENTS.get(lane)
        if not spec or lane.startswith("host:"):
            raise _wt.Refused("lane", f"{lane or 'no lane'}: not a lane that can review")
        if lane == p.agent:
            raise _wt.Refused("lane", "the reviewer must be a different lane from the "
                                      "author's: a challenge from the same model shares its blind spots")
        import port as port_mod
        mine, theirs = port_mod.vendor_of(p.agent), port_mod.vendor_of(lane)
        if mine == theirs and mine != "unknown":
            raise _wt.Refused("lane", f"the reviewer must be another vendor; both are {mine}")
        if spec.get("unavailable"):
            raise _wt.Refused("lane", f"{spec['label']}: {spec['unavailable']}")
        if self._challenge_sandbox():          # refuse early, before any reservation
            self._challenge_login(lane, spec)
        lock = self.__dict__.setdefault("_chl_lock", threading.Lock())
        starting = self.__dict__.setdefault("_chl_starting", set())
        # Check and reserve in one hold: two quick clicks must not both pass
        # the busy check while the first is still freezing its snapshot.
        with lock:
            if p.id in starting or any(c.get("state") == "running"
                                       for c in p.challenges or ()):
                raise _wt.Refused("busy", "a challenge of this branch is already running")
            starting.add(p.id)
        try:
            return self._challenge_start(p, pane_id, lane, spec, criteria, lock)
        finally:
            with lock:
                starting.discard(p.id)

    # The reviewer's own lane, at its most read-only (vendor-enforced, set
    # and read back before the prompt goes). Claude and Grok get the same
    # from posture "strict"; the sandbox is the layer under all of them.
    REVIEWER_CONFIG = REVIEWER_CONFIG
    UNSANDBOXED_ENV = "CORRAL_CHALLENGE_UNSANDBOXED"
    # A sandboxed reviewer never renews its sign-in (review_egress.LANE_DENY):
    # the token must outlive the challenge, with room to spare.
    REVIEW_LOGIN_MIN_S = 45 * 60
    MAX_EXPORT_BYTES = 2 << 30         # of the frozen tree a reviewer reads

    def _challenge_sandbox(self):
        """True when the reviewer runs sandboxed; False only when the host
        cannot sandbox and the operator opted out in the environment;
        otherwise a refusal naming why."""
        ok, why = _sbx.available()
        if ok:
            return True
        if os.environ.get(self.UNSANDBOXED_ENV) == "1":
            return False
        raise _wt.Refused("sandbox", f"{why}. A blind reviewer reads a diff nobody has "
                                     f"vetted, so it only runs sandboxed; on a host that "
                                     f"cannot, set {self.UNSANDBOXED_ENV}=1 to accept that")

    def _challenge_login(self, lane, spec):
        """Refuse a sandboxed reviewer whose sign-in would lapse mid-review."""
        why = review_login_refusal(lane, spec.get("label") or lane, self.REVIEW_LOGIN_MIN_S)
        if why:
            raise _wt.Refused("login", why)

    def _challenge_start(self, p, pane_id, lane, spec, criteria, lock):
        sandboxed = self._challenge_sandbox()
        if sandboxed:
            self._challenge_login(lane, spec)
        snap = self.worktree_snapshot(pane_id)
        e = self.worktree_entry(p) or {}
        base = (e.get("base_ref") or "")[len("refs/heads/"):] or None
        prompt, partial, omitted = _chl.build_prompt(criteria, base, snap.get("diff"))
        branch = (e.get("branch") or "")[len("refs/heads/"):] or "branch"
        rec = {"id": uuid.uuid4().hex[:12], "tree": snap.get("tree"),
               "digest": (snap.get("summary") or {}).get("digest"), "lane": lane,
               "laneLabel": spec.get("label"), "model": None, "reviewerPane": None,
               "state": "running", "verdict": None, "findings": [], "raw": "",
               "partial": partial, "omitted": omitted[:200], "criteria": criteria[:_chl.MAX_CRITERIA],
               "at": _core._now(), "error": None, "sandboxed": sandboxed, "declined": []}
        with lock:
            kept = ([rec] + [c for c in p.challenges or ()])[:_chl.MAX_CHALLENGES]
            gone = [c for c in p.challenges or () if c not in kept]
            p.challenges = kept
        for c in gone:
            self._challenge_drop_tree(p, c["id"])
        r = None
        try:
            # The reviewer reads the frozen tree, not the live checkout: it is
            # what the findings are about, and it is nobody's working copy.
            tree_dir = self._challenge_export(p, e, rec["id"], rec["tree"])
            cwd = tree_dir / e["subdir"] if e.get("subdir") else tree_dir
            if not cwd.is_dir():
                cwd = tree_dir
            # Reviewer fields go in before start(): MCP servers are fixed at
            # session/new, and the sandbox wraps the very first spawn.
            r = self.create(lane, str(cwd), posture="strict", background=True,
                            challenge_of=p.id, review_tree=str(tree_dir),
                            review_sandboxed=sandboxed)
            r.title, r.title_locked = f"challenge · {branch}"[:80], True
            r.save_meta()
            rec["reviewerPane"], rec["model"] = r.id, r.model
            if r.state == "dead":
                raise acp.AgentError(r.error or "the reviewer's agent did not start")
            r.send(prompt, via="challenge")
        except Exception as err:                 # noqa: BLE001 — recorded, never raised past here
            if r is not None:
                try:
                    self.close(r.id)             # no prompt went: nothing to keep
                except Exception:                # noqa: BLE001
                    pass
            self._challenge_set(p, rec["id"], state="failed", error=str(err)[:400],
                                reviewerPane=rec["reviewerPane"], model=rec["model"])
            return dict(rec)
        self._challenge_set(p, rec["id"], reviewerPane=r.id, model=r.model)
        threading.Thread(target=self._challenge_watch, args=(p, rec["id"], r),
                         daemon=True, name=f"challenge-{rec['id']}").start()
        return dict(rec)

    def _challenge_export(self, p, e, cid, tree):
        """Write `tree` out as a read-only directory under the author pane's
        dir and return it. Streams `git archive`; members that would land
        outside it (absolute or escaping links) are skipped; over
        MAX_EXPORT_BYTES is refused."""
        dest = p.dir / "challenges" / cid / "tree"
        dest.mkdir(parents=True, exist_ok=False)
        try:
            _wt.export_tree(e, tree, dest, self.MAX_EXPORT_BYTES)
        except _wt.Refused:
            raise _wt.Refused("size", "this branch's tree is too big to hand a "
                                      "reviewer a copy") from None
        except _wt.GitError as err:
            raise acp.AgentError("could not export the frozen tree: "
                                 f"{err.err.strip()[:200]}") from None
        for root, dirs, files in os.walk(dest):  # read-only, the layer under the sandbox
            for f in files:
                fp = os.path.join(root, f)
                if not os.path.islink(fp):
                    os.chmod(fp, os.stat(fp).st_mode & 0o555)
            os.chmod(root, 0o555)
        return dest

    def _challenge_drop_tree(self, p, cid):
        """Remove a challenge's frozen tree (it is read-only on purpose)."""
        d = p.dir / "challenges" / cid
        if not d.exists():
            return
        for root, dirs, _files in os.walk(d):
            os.chmod(root, 0o755)
        shutil.rmtree(d, ignore_errors=True)

    def close(self, pane_id, by=None):
        p = super().close(pane_id, by=by)
        eg = getattr(p, "_egress", None)
        if eg is not None:
            eg.close()                       # a closed reviewer keeps no way out
        return p

    def _challenge_egress(self, r, host, allowed):
        """Record on the author's challenge each host its reviewer reached
        for: allowed ones as a list, refused ones as a warning."""
        p = self.panes.get(r.challenge_of)
        if not p:
            return
        lock = self.__dict__.setdefault("_chl_lock", threading.Lock())
        key = "egress" if allowed else "egressRefused"
        with lock:
            c = next((c for c in p.challenges or () if c.get("reviewerPane") == r.id), None)
            if not c or host in (c.get(key) or []):
                return
            hosts = (list(c.get(key) or []) + [str(host)[:200]])[-20:]
        self._challenge_set(p, c["id"], **{key: hosts})

    def _reviewer_restore(self):
        """After restore(): a reviewer's containment comes from its author's
        challenge records too, never from its own meta.json alone (which an
        unsandboxed reviewer could reach). Marks only; never loosens."""
        for p in list(self.panes.values()):
            for c in p.challenges or ():
                r = self.panes.get(c.get("reviewerPane") or "")
                if r is None:
                    continue
                r.challenge_of = p.id
                if c.get("sandboxed"):
                    r.review_sandboxed = True
                if not r.review_tree:
                    r.review_tree = str(p.dir / "challenges" / c["id"] / "tree")

    def _challenge_declined(self, r, tool_call):
        """Record on the author's challenge what its reviewer tried to do."""
        p = self.panes.get(r.challenge_of)
        if not p:
            return
        lock = self.__dict__.setdefault("_chl_lock", threading.Lock())
        with lock:
            c = next((c for c in p.challenges or () if c.get("reviewerPane") == r.id), None)
            if not c:
                return
            row = {"title": str(tool_call.get("title") or "")[:200],
                   "kind": str(tool_call.get("kind") or "")[:40], "at": _core._now()}
            declined = (list(c.get("declined") or []) + [row])[-20:]
        self._challenge_set(p, c["id"], declined=declined)

    def _challenge_set(self, p, cid, **fields):
        with self._chl_lock:
            for c in p.challenges or ():
                if c["id"] == cid:
                    c.update(fields)
                    out = dict(c)
                    break
            else:
                return None
        p.save_meta()
        p.emit("worktree", {"challenge": {"id": cid, "state": out["state"]}}, activity=False)
        return out

    def _challenge_watch(self, p, cid, r):
        """Wait for the reviewer's turn to end, its death, or the timeout (C7).
        Never leaves the challenge `running`: that would refuse every later one."""
        try:
            self._challenge_wait(p, cid, r)
        except Exception as err:                 # noqa: BLE001 — recorded, never stranded
            self._challenge_set(p, cid, state="failed",
                                error=f"the hub could not read the review: {err!r}"[:400])

    def _challenge_wait(self, p, cid, r):
        deadline = time.monotonic() + self.CHALLENGE_TIMEOUT_S
        while True:
            if self.panes.get(r.id) is not r:
                self._challenge_set(p, cid, state="failed", error="the reviewer pane was closed")
                return
            if r.state == "dead":
                self._challenge_set(p, cid, state="failed",
                                    error=r.error or "the reviewer's agent stopped")
                return
            if r.state == "detached":
                self._challenge_set(p, cid, state="failed", error="the reviewer pane was paused")
                return
            text, complete = r.last_answer()
            if complete and r.state not in ("busy", "starting", "needs-you"):
                parsed = _chl.parse_answer(text)
                raw = text[:_chl.MAX_RAW]
                if parsed is None:
                    self._challenge_set(p, cid, state="unparsed", raw=raw, findings=[],
                                        model=r.model)
                else:
                    self._challenge_set(p, cid, state="done", raw=raw, model=r.model,
                                        verdict=parsed["verdict"], findings=parsed["findings"])
                return
            if time.monotonic() > deadline:
                self._challenge_set(p, cid, state="timed_out",
                                    error=f"no answer within {int(self.CHALLENGE_TIMEOUT_S // 60)} "
                                          f"minutes; the reviewer pane is left open")
                return
            time.sleep(self.CHALLENGE_POLL_S)

    def worktree_discard(self, pane_id, tree):
        """Preflight, then stop the agent (cancel, then end its process group),
        then discard (D9).

        The preflight refuses what stopping the agent cannot fix (an unsettled
        op, a foreign process inside the worktree, a worktree that is not ours)
        while the agent still runs, so a refusal never costs its turn.
        """
        def go(p, e):
            reg = self.worktree_registry()
            alive = bool(p.client and p.client.alive)
            # The client's own group id (it starts the agent in a new session).
            pg = getattr(p.client, "pgid", None) if alive else None
            _wt.discard_preflight(e, reg, agent_pgids={pg} if pg else (),
                                  tree=tree, tmp_dir=p.dir)
            # What _wt needs to recognise an index.lock this agent's git left;
            # with no live client, the agent is already gone.
            cp = getattr(p.client, "p", None)
            # Under a keeper, p.pid is the keeper's: the process whose git left
            # a lock is the adapter, so name that one.
            stale = {"pid": (getattr(cp, "adapter_pid", None) or getattr(cp, "pid", None)
                             or p.pid) if alive else p.pid,
                     "start": p.pid_start,
                     "lock": _wt._index_path(e["path"]) + ".lock",
                     "stopped_at": time.time()}
            if alive:
                p._expect_exit = True
                with contextlib.suppress(Exception):
                    p.client.cancel(p.acp_session)
                p.client.close()           # TERM then KILL of the adapter's group
                p.client = None
                stale["stopped_at"] = time.time()
            p.pid = p.pgid = p.pid_start = None
            p.keeper = None
            p.state = "detached"
            r = _wt.discard(e, tree, registry=reg, tmp_dir=p.dir, stale_lock=stale)
            p.worktree_blocked = self._worktree_blocked_reason(self.worktree_entry(p))
            p.save_meta()
            p.emit("worktree", {"discarded": r}, activity=False)
            p.emit("note", {"text": f"branch discarded: kept as {r['recovery_ref']}; "
                                    f"files moved to {r['trash_path']}"})
            return r
        return self._worktree_action(pane_id, go, drain_after=False)

    # Delta contract (docs/PERF-REVIEW-2026-10-04.md, plan item 3). A request
    # with a `since` cursor and no `full` is a poller asking what changed: it
    # gets each pane's events past its cursor, but a pane's `commands` and
    # `config` only when that pane's cursor is 0 (new to the client), and none
    # of the host-wide fields in LIGHT_OMITS. No `since`, or `full`, is the
    # whole document, as before. The browser always asks `full`.
    # moduleNotices is added by the hub's route on the full form only.
    LIGHT_OMITS = ("agents", "claudeAuth", "catalog", "archived",
                   "cwdSuggestions", "schedule")
    PANE_LIGHT_OMITS = ("commands", "config")

    def state(self, since=None, full=None):
        light = since is not None and not full
        since = since or {}
        panes = []
        # Copy with list(): another thread may add or remove panes mid-iteration.
        for p in list(self.panes.values()):
            cur = since.get(p.id, 0)
            snap = p.snapshot(cur)
            if light and cur:
                for k in self.PANE_LIGHT_OMITS:
                    snap.pop(k, None)
            panes.append(snap)
        # Panes from another hub (drive_remote.Remote.views), after the local ones.
        extra = getattr(self, "extra_panes", None)
        if extra is not None:
            try:
                panes.extend(extra(since))
            except Exception:                       # noqa: BLE001
                pass
        if light:
            return {"panes": panes, "agentGroups": agent_groups(),
                    "postures": sorted(POSTURES), "defaultCwd": str(default_cwd()),
                    "dataDir": str(STATE), "notRestored": self.not_restored,
                    "light": True, "at": int(time.time())}
        agents, claude_auth_status, checked_at = AVAIL.read()
        return {"panes": panes,
                "agents": agents,
                # When `agents` was measured (the availability worker's last pass).
                "agentsCheckedAt": int(checked_at),
                # The Claude login's expiry, for the rail's early warning (cached).
                "claudeAuth": claude_auth_status,
                # Group definitions ship with `agents`, whose `group` tags reference them.
                "agentGroups": agent_groups(),
                "postures": sorted(POSTURES),
                # Default cwd, decided by the host (see default_cwd).
                "defaultCwd": str(default_cwd()),
                # Where transcripts live on this machine, shown in the empty state.
                "dataDir": str(STATE),
                # Real directories on this host, offered as a datalist; the field stays free text.
                "cwdSuggestions": cwd_suggestions(
                    [p.cwd for p in list(self.panes.values())]),
                "catalog": self.catalog,
                "archived": self.archived(),
                # Panes the roster cap kept from being restored; surfaced, not hidden.
                "notRestored": self.not_restored,
                # Scheduled prompts (schedule.py) — what will start on its own.
                "schedule": (self.schedule.list()
                             if getattr(self, "schedule", None) else []),
                # Panel runs (panel.py): running, and done ones until acknowledged.
                "panels": (self.panels.list()
                           if getattr(self, "panels", None) else []),
                "at": int(time.time())}
