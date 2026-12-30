"""dead_ends — every place the wall hands the operator a shell command.

The rule (test_dead_ends.py, in CI): a message that tells someone to run a
command needs a button that does it, or a reason it cannot have one. ChatGPT,
Grok and Gemini sign-ins were such messages for months before anyone asked.

Each row: (file, a piece of the message, how it is excused).
    button: what on the wall does the same thing
    reason: why no button should
    debt:   it should have one and does not. DEBT_MAX only ever goes down.
"""
DEBT_MAX = 6

ROWS = (
    ("auth.py", "corral-light key enroll", "reason: this browser is not paired yet, so a button "
     "on it must not work; the terminal is the proof you are at the machine"),
    ("auth.py", "corral-light pair --break-glass", "reason: the recovery path past a lost key"),
    ("codex_launcher.py", "npm install", "button: Fix it"),
    ("codex_launcher.py", "not logged in", "button: Sign in"),
    ("grok_launcher.py", "not logged in", "button: Sign in"),
    ("claude_auth.py", "Claude login expire", "button: Sign in"),
    ("claude_auth.py", "could not read the Claude login", "button: Sign in"),
    ("drafts.py", "Draft ONE small", "reason: the brief an agent reads, not shown as a step for you"),
    ("claude_login.py", "sign-in opens", "reason: refused because you are on another device"),
    ("claude_login.py", "no display to open", "reason: this machine cannot show a browser"),
    ("claude_login.py", "CLI was not found", "reason: Corral does not install vendors' own apps"),
    ("sessions.py", "on the hub machine, then Resume", "button: Sign in"),
    ("hublink.py", "corral-light hubs forget", "debt: Forget on the Other hubs page"),
    ("hublink.py", "corral-light hubs reclaim", "debt: Take it back, on the Other hubs page"),
    ("hublink.py", "corral-light reopen", "button: Reopen, in the closed conversations list"),
    ("hublink.py", "corral-light hubs fetch", "reason: it needs a checkout only you can name"),
    ("lanes.py", "brew upgrade", "reason: printed by a terminal command, never on the wall"),
    ("lanes.py", "grok update", "reason: printed by a terminal command, never on the wall"),
    ("module_fetch.py", "corral-light module key add", "reason: a secret is typed in a terminal, "
     "never into the wall"),
    ("panel.py", "rounds run:", "reason: a line of the panel's record, not an instruction"),
    ("panel.py", "corral-light consult panel ack", "button: Acknowledge, on the panel's card"),
    ("roles.py", "corral-light later", "button: Schedule it, in the New dialog"),
    ("sessions.py", "corral-light worktrees", "debt: resolve an unfinished branch action"),
    ("sessions.py", "git -C", "debt: switch the branch back"),
    ("worktrees.py", "gh auth login", "debt: GitHub in Settings, Sign-ins"),
    ("worktrees.py", "corral-light worktrees", "debt: resolve an unfinished branch action"),
)
