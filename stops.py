#!/usr/bin/env python3
"""stops — why a conversation stopped, in plain words, and what to do next.

One table for everything that reads a stop: the friction report counts by
`cause`, and the wall shows `say` with a button per action. A new kind of stop
is one more row here, so it cannot be reported without a next step or offered
one without being counted.

The vendor's own error is never replaced: callers keep it beside `say`.
"""
import re
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:                                 # pragma: no cover — 3.9+ has it
    ZoneInfo = None

# What the wall can do about a stop. Each is a real button (static/app.js).
ACTIONS = ("sign-in", "resume", "resume-at", "carry", "again", "repair")
UNEXPLAINED = "unexplained"

# First match wins. (cause, label, pattern, say, actions)
ROWS = (
    ("closed", "Closed by you", r"closed by you", "", ()),
    ("draft-limit", "A drafted fix reached its limit", r"Reached maximum budget",
     "This draft used what a draft may use. What it had is on its branch; Resume "
     "carries on without that limit.", ("resume",)),
    ("sign-in", "Signed out",
     r"Authentication required|login expired|is not signed in|not logged in|"
     r"OAuth session expired|could not be refreshed|-32000",
     "This assistant is signed out.", ("sign-in",)),
    ("usage-limit", "Usage limit reached",
     r"(session|usage|weekly|\d+-hour) limit|usageLimitExceeded|'errorKind': 'rate_limit'",
     "You have used up this assistant's allowance for now.", ("resume-at", "carry", "resume")),
    ("no-model", "The model was not offered",
     r"offers no model matching|did not return any models",
     "The assistant did not offer the model Corral asked for. This is often "
     "brief; try again, or pick another model.", ("again",)),
    ("settings", "A settings file is broken",
     r"skipped the invalid settings file",
     "A Claude settings file is not valid, so Claude would not start. The "
     "file is named below; once it is fixed, start again.", ("again",)),
    ("not-installed", "Part of Corral is missing",
     r"adapter not installed|runtime missing",
     "A part this assistant needs is not installed.", ("repair", "resume")),
    ("conversation-gone", "The vendor lost the conversation",
     r"Resource not found|No conversation found|session not found",
     "The assistant no longer has this conversation, so it cannot be resumed. "
     "Corral kept the transcript; carry it to a fresh one.", ("carry",)),
    ("outage", "The vendor was unavailable",
     r"Overloaded|Connection refused|\b(500|502|503|529)\b",
     "The assistant's service did not answer. It usually comes back in a few "
     "minutes.", ("resume", "carry")),
)
_ROWS = tuple((c, l, re.compile(p, re.I), s, a) for c, l, p, s, a in ROWS)
LABELS = {**{r[0]: r[1] for r in ROWS}, UNEXPLAINED: "Stopped for another reason"}

# "resets 2:40pm (America/Phoenix)", "try again at 5:26 PM". A wording with a
# date in it does not match: no time is better than the wrong day.
_RESET_RE = re.compile(
    r"(?:resets|try again at)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b"
    r"(?:\s*\(([A-Za-z_]+(?:/[A-Za-z_+-]+)*)\))?", re.I)
RESET_SLACK_S = 120             # a little after, so the vendor's clock agrees


def reset_at(reason, now=None):
    """The next time the vendor's stated reset comes round, as UTC, or None."""
    m = _RESET_RE.search(str(reason or ""))
    if not m:
        return None
    hour, minute = int(m[1]), int(m[2] or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    now = now or datetime.now(timezone.utc)
    zone = None
    if m[4]:
        try:
            zone = ZoneInfo(m[4])
        except Exception:                           # noqa: BLE001 — unknown zone
            return None
    local = now.astimezone(zone)                    # None: this machine's zone
    at = local.replace(hour=hour % 12 + (12 if m[3].lower() == "pm" else 0),
                       minute=minute, second=0, microsecond=0)
    if at <= local:
        at += timedelta(days=1)
    return (at + timedelta(seconds=RESET_SLACK_S)).astimezone(timezone.utc)


def classify(reason, now=None):
    """{"cause", "label", "say", "actions", "resetAt"} for one stop."""
    text = str(reason or "")
    for cause, label, pat, say, actions in _ROWS:
        if pat.search(text):
            break
    else:
        cause, label = UNEXPLAINED, LABELS[UNEXPLAINED]
        say = ("The assistant stopped. Your conversation is kept." if text.strip() else
               "The assistant stopped without saying why. Your conversation is kept.")
        actions = ("resume", "carry")
    at = reset_at(text, now) if "resume-at" in actions else None
    return {"cause": cause, "label": label, "say": say,
            "actions": [a for a in actions if a != "resume-at" or at],
            "resetAt": at.strftime("%Y-%m-%dT%H:%M:%SZ") if at else None}
