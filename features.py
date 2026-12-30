"""Feature switches: the operator turns whole Corral features off and on.

    ~/.config/corral-light/features-off.json   {"off": {"<feature>": "why"}}

Same contract as lanes-off.json: read on every call (no restart), and the file
only ever switches a feature OFF. A missing file means everything is on; an
unreadable one switches nothing off and says so in the log. An unknown name in
the file is ignored, never an error.

A feature that is off answers its API routes with 404 "switched off by the
operator", and its background work (where it has any) skips. Its data stays
on disk, so switching it back on loses nothing.

Why it exists: Tier 2 of the 2026-12-09 harness audit. Each low-use feature
is switched off for 14 days before its code is deleted, so a removal is
proven by living without it, not argued.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

# name -> label, one-line description, API route prefixes it owns.
FEATURES = {
    "modules": {
        "label": "Modules",
        "desc": "Plugin modules (finops feed, vendor reports) and their background feed",
        "routes": ("/api/modules", "/api/module/"),
    },
    "worktrees": {
        "label": "Own branches (worktrees)",
        "desc": "A pane on its own git branch, with snapshot, challenge, commit and publish",
        "routes": ("/api/session/worktree",),   # also covers /api/session/worktrees
    },
    "tests": {
        "label": "Test runs on the review card",
        "desc": "Run the repository's configured test command on a review's frozen tree, "
                "sandboxed; the badge is information only",
        "routes": ("/api/session/worktree/test",),   # also covers .../testlog
    },
    "rigs": {
        "label": "Rigs and roles",
        "desc": "Saved seat sets and role presets for new panes",
        "routes": ("/api/session/rigs", "/api/session/roles"),
    },
    "schedule": {
        "label": "Scheduled jobs",
        "desc": "Schedule a prompt to run later; jobs already saved keep their own on/off switch",
        "routes": ("/api/session/schedule",),
    },
    "transcripts": {
        "label": "Transcript search and digest",
        "desc": "Full-text search over past panes and the daily digest",
        "routes": ("/api/session/search", "/api/session/digest"),
    },
    "friction": {
        "label": "What gets in the way",
        "desc": "\"This was annoying\" and the report of what keeps stopping you",
        "routes": ("/api/friction",),
    },
    "port": {
        "label": "Carry a conversation to a fresh pane",
        "desc": "Move a conversation to another lane or host",
        "routes": ("/api/session/port",),
    },
}

# The switch routes themselves can never be switched off.
NEVER_GATED = ("/api/features",)


def config_path():
    return Path(os.environ.get("CORRAL_LIGHT_CONFIG_DIR",
                               Path.home() / ".config/corral-light")) / "features-off.json"


def off(path=None):
    """{feature: why} for every known feature switched off. Never raises."""
    path = Path(path or config_path())
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"corral-light: features-off: {path} unreadable ({type(e).__name__}); "
              f"no feature switched off by it", file=sys.stderr, flush=True)
        return {}
    raw = data.get("off") if isinstance(data, dict) else None
    if isinstance(raw, list):
        raw = {str(k): "" for k in raw}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v or "") for k, v in raw.items() if k in FEATURES}


def is_on(name, path=None):
    return name not in off(path)


def gated(route, path=None):
    """The feature that owns `route` when that feature is off, else None."""
    if route.startswith(NEVER_GATED):
        return None
    switched = off(path)
    if not switched:
        return None
    for name, spec in FEATURES.items():
        if name in switched and route.startswith(spec["routes"]):
            return name
    return None


def listing(path=None):
    """The dialog's rows: every feature, on or off, with why."""
    switched = off(path)
    return [{"name": n, "label": s["label"], "desc": s["desc"],
             "on": n not in switched, "why": switched.get(n, "")}
            for n, s in FEATURES.items()]


def set_on(name, on, why="", path=None):
    """Switch one feature; returns the new listing. Atomic write."""
    if name not in FEATURES:
        raise ValueError(f"unknown feature {name!r}")
    path = Path(path or config_path())
    if path.exists():
        # Never overwrite a file we could not read: that would silently
        # switch back on whatever the operator had switched off in it.
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ValueError(f"{path.name} is unreadable ({type(e).__name__}); "
                             f"fix or remove it first") from e
    current = off(path)
    if on:
        current.pop(name, None)
    else:
        current[name] = str(why or "switched off in the Features dialog")[:200]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".features-off.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"off": current}, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return listing(path)
