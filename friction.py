#!/usr/bin/env python3
"""friction — what got in the operator's way, counted from what Corral kept.

    corral-light friction            the report
    corral-light friction --json     the same, for a script
    corral-light friction --job      one FINDINGS line when a new problem
                                     leads the list, else nothing

Nobody files a complaint about most friction: 11 conversations had stopped on
a sign-in before anyone asked for a button (2026-12-29). So this reads the
stops in panes/*/events.jsonl and the sign-ins that did not finish, groups
them by cause (stops.py), and names ONE thing to fix. "This was annoying" (the
wall) covers what logs cannot see: a thing that works, badly.

It keeps counts, causes, assistants and dates. Never a prompt, an answer or a
path. The operator's own notes stay on this machine.

fixes.json in the repository records what each fix was meant to lower, and
the report says whether it did, once there are 28 days to judge by.
"""
import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import stops

ROOT = Path(__file__).resolve().parent
WINDOW_D = 30
MIN_COUNT = 3               # fewer than this in the window is not a pattern
JUDGE_D = 28                # days after a fix before it is judged
SAME_STOP_S = 600           # a failed retry within this is the same stop
NOTE_MAX = 280
NOTES_KEEP = 500
CACHE_S = 300
NOT_FRICTION = ("closed", "draft-limit")
_lock = threading.Lock()
_cache = {}


def _state():
    import sessions
    return Path(sessions.STATE)


def _when(s):
    try:
        return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ── what happened ─────────────────────────────────────────────────────────

_MARKS = (b'"dead"', b'"resumed"', b'"user"')


def pane_stops(path):
    """[{at, cause, back}] for one pane's log. `back`: used again afterwards."""
    out = []
    try:
        with open(path, "rb") as f:
            for line in f:
                if not any(m in line[:400] for m in _MARKS):
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                kind, at = d.get("kind"), _when(d.get("at"))
                if kind in ("resumed", "user") and out:
                    out[-1]["back"] = True
                elif kind == "dead" and at:
                    cause = stops.classify((d.get("data") or {}).get("reason"))["cause"]
                    if out and not out[-1]["back"] and \
                            (at - out[-1]["at"]).total_seconds() < SAME_STOP_S:
                        continue            # a retry that failed: one stop, first cause
                    out.append({"at": at, "cause": cause, "back": False})
    except OSError:
        pass
    return out


def _agent(pane_dir):
    try:
        m = json.loads((pane_dir / "meta.json").read_text(encoding="utf-8"))
        return None if m.get("ephemeral") or m.get("challenge_of") else str(m.get("agent") or "?")
    except (OSError, ValueError, AttributeError):
        return "?"


def events(state, since):
    """Every friction event since `since`: stops, and sign-ins left unfinished."""
    out = []
    panes = Path(state) / "panes"
    for d in (sorted(panes.iterdir()) if panes.is_dir() else ()):
        log = d / "events.jsonl"
        try:
            if log.stat().st_mtime < since.timestamp():
                continue
        except OSError:
            continue
        hits = [s for s in pane_stops(log)
                if s["at"] >= since and s["cause"] not in NOT_FRICTION]
        agent = _agent(d) if hits else None
        if agent:                           # a script's own pane is not the operator's
            out += [dict(s, agent=agent) for s in hits]
    for f in sorted(Path(state).glob("*-login.jsonl")):
        for d in _lines(f):
            at = _when(d.get("at"))
            if at and at >= since and d.get("event") in ("refused", "check-status",
                                                         "gave-up", "closed"):
                out.append({"at": at, "cause": "sign-in-unfinished", "back": False,
                            "agent": f.name.split("-login")[0]})
    return out


def _lines(path):
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


# ── "This was annoying" ───────────────────────────────────────────────────

def _notes_path(state):
    return Path(state) / "friction-notes.jsonl"


def add_note(state, text="", where=None, note_id=None):
    """Save a tap, or put words to one (`note_id`). Returns its id."""
    text = " ".join(str(text or "").split())[:NOTE_MAX]
    where = {k: str(v)[:80] for k, v in (where or {}).items()
             if k in ("agent", "state", "cause", "screen", "said") and v}
    with _lock:
        rows = _lines(_notes_path(state))
        row = next((r for r in rows if r.get("id") == note_id), None) if note_id else None
        if note_id and row is None:
            raise ValueError("no such note")
        if row is None:
            now = datetime.now(timezone.utc)
            row = {"id": f"n{time.time_ns():x}", "at": _iso(now), "where": where}
            rows.append(row)
        row["text"] = text
        _write(_notes_path(state), "".join(json.dumps(r) + "\n" for r in rows[-NOTES_KEEP:]))
    _cache.clear()
    return row["id"]


def close_note(state, note_id):
    """Take a note off the list. It stays in the file, marked done."""
    with _lock:
        rows = _lines(_notes_path(state))
        row = next((r for r in rows if r.get("id") == note_id), None)
        if row is None:
            raise ValueError("no such note")
        row["done"] = _iso(datetime.now(timezone.utc))
        _write(_notes_path(state), "".join(json.dumps(r) + "\n" for r in rows))
    _cache.clear()


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ── the report ────────────────────────────────────────────────────────────

LABELS = {**stops.LABELS, "sign-in-unfinished": "A sign-in that did not finish"}


def fixes(path=None):
    """[{cause, shipped, what}] from fixes.json; unreadable is empty."""
    try:
        rows = json.loads(Path(path or ROOT / "fixes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict) and _when(str(r.get("shipped")) + "T00:00:00")]


def judge(fix, evs, now):
    """Did the fix lower its number? Stops nobody came back from, per 30 days."""
    ship = _when(fix["shipped"] + "T00:00:00")
    mine = [e for e in evs if e["cause"] == fix["cause"] and not e["back"]]
    before = sum(ship - timedelta(days=60) <= e["at"] < ship for e in mine) / 2
    days = (now - ship).total_seconds() / 86400
    after = sum(e["at"] >= ship for e in mine)
    row = {"cause": fix["cause"], "what": str(fix.get("what") or "")[:160],
           "shipped": fix["shipped"], "before": round(before, 1), "after": None}
    if days < JUDGE_D:
        row["verdict"] = f"too early: judged on {(ship + timedelta(days=JUDGE_D)):%Y-%m-%d}"
        return row
    row["after"] = round(after * 30 / days, 1)
    row["verdict"] = ("too few before to tell" if before < 1 else
                      "it helped" if row["after"] <= before / 2 else
                      "a little better" if row["after"] < before else "no better")
    return row


def report(state=None, now=None, fixes_path=None):
    """The whole report as data. `top` is the one thing to fix, or None."""
    state = Path(state or _state())
    now = now or datetime.now(timezone.utc)
    fx = fixes(fixes_path)
    since = now - timedelta(days=2 * WINDOW_D)
    for f in fx:
        since = min(since, _when(f["shipped"] + "T00:00:00") - timedelta(days=60))
    evs = events(state, since)
    edge, prev = now - timedelta(days=WINDOW_D), now - timedelta(days=2 * WINDOW_D)
    items = {}
    for e in evs:
        if e["at"] < prev:
            continue
        it = items.setdefault(e["cause"], {
            "cause": e["cause"], "label": LABELS.get(e["cause"], e["cause"]),
            "count": 0, "lost": 0, "before": 0, "last": None, "agents": {}})
        if e["at"] < edge:
            it["before"] += 1
            continue
        it["count"] += 1
        it["lost"] += not e["back"]
        it["last"] = max(it["last"] or "", _iso(e["at"]))
        it["agents"][e["agent"]] = it["agents"].get(e["agent"], 0) + 1
    # A stop nobody came back from costs more than one they shrugged off.
    ranked = sorted((i for i in items.values() if i["count"]),
                    key=lambda i: (-(i["count"] + i["lost"]), i["cause"]))
    notes = [n for n in _lines(_notes_path(state)) if not n.get("done")]
    return {"at": _iso(now), "days": WINDOW_D, "items": ranked,
            "top": next((i["cause"] for i in ranked if i["count"] >= MIN_COUNT), None),
            "notes": notes[-20:][::-1],
            "fixes": [judge(f, evs, now) for f in fx]}


def cached(state=None):
    """report(), at most once per CACHE_S: the wall may ask often."""
    key = str(state or _state())
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    r = report(state)
    _cache[key] = (time.monotonic(), r)
    return r


def render(r):
    out = [f"What got in the way, last {r['days']} days"]
    for i in r["items"]:
        who = ", ".join(f"{a} {n}" for a, n in sorted(i["agents"].items(), key=lambda x: -x[1]))
        out.append(f"  {i['count']:>3}  {i['label']} ({who}); {i['lost']} never picked "
                   f"up again; {i['before']} in the {r['days']} days before")
    if not r["items"]:
        out.append("  nothing stopped")
    out += [f"  you said: {n.get('text') or '(a tap, no words)'}  [{n['at'][:10]}]" for n in r["notes"]]
    out += [f"  fix {f['shipped']}, {LABELS.get(f['cause'], f['cause'])}: {f['verdict']}"
            for f in r["fixes"]]
    out.append(f"Fix first: {LABELS.get(r['top'], r['top'])}" if r["top"]
               else "Nothing happens often enough to fix first.")
    return "\n".join(out)


def job(r, state):
    """One line when the leader changed or a new note arrived; else None."""
    seen_path = Path(state) / "friction-seen.json"
    try:
        seen = json.loads(seen_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    now = {"top": r["top"], "note": (r["notes"][0]["id"] if r["notes"] else None)}
    said = []
    if now["top"] and now["top"] != seen.get("top"):
        i = next(i for i in r["items"] if i["cause"] == now["top"])
        said.append(f"{i['label']}: {i['count']} times in {r['days']} days, "
                    f"{i['lost']} never picked up again")
    if now["note"] and now["note"] != seen.get("note"):
        said.append(f"{len(r['notes'])} open \"This was annoying\" note(s)")
    if now != seen:
        _write(seen_path, json.dumps(now))
    return "FINDINGS: Corral friction: " + "; ".join(said) if said else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="corral-light friction", description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--job", action="store_true", help="for a scheduler: speak only on change")
    a = ap.parse_args(argv)
    r = report()
    if a.job:
        line = job(r, _state())
        if line:
            print(line, flush=True)
        return 0
    print(json.dumps(r, indent=1) if a.json else render(r), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
