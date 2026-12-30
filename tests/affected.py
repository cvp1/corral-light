#!/usr/bin/env python3
"""Which tests a change touches, from the import graph and the paths tests
name. Nothing runs unless --run. Stdlib only. (Ported from ranch-radio's
tests/affected.py, 2026-12-09; the operator's rule: test only what a change's
dependencies select, and leave the full suite to CI.)

    python3 tests/affected.py                  changed vs origin/master: committed,
                                               staged, unstaged and untracked
    python3 tests/affected.py --base main
    python3 tests/affected.py hub.py static/app.js   these files, whatever git says
    python3 tests/affected.py --why            each run with the file that pulled it in
    python3 tests/affected.py --run            run them (unittest + node selftests)

A run is picked when a changed file is
  - imported by the test, directly or through anything it imports (ast; imports
    inside functions count, since tests import `sessions` and `hub` late);
  - named as a path in the test's source ("static/app.js", "hub.py");
  - the test itself;
  - a page asset (static/): test_browser_files, every selftest_*.mjs, and the
    UI-call structural check, plus tests that name the file;
  - hub.py: also the route-allowlist structural check.
corral_core/ (shared with full Corral) and the CI wiring (.github/) pick every
run. tests/ci_shard.py and tests/ci_durations.json decide where a test runs,
never whether it passes: they pick nothing but say so. Docs pick nothing.

    python3 tests/affected.py --mac --base origin/master    yes or no, and why:
                                               does CI need its macOS job? (mac_needed)

    import affected; affected.select(["panel.py"]) -> {"test_panel": "panel.py", ...}
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Every run of this module would run the whole suite: it star-imports the rest.
SUITE = "test_corral_light"
UI_CHECK = "test_corral_light.EveryUiCallHasADefinition"
ROUTE_CHECK = "test_corral_light.StructuralIndependence"
EVERYTHING = ("corral_core/", ".github/")
SPLIT_ONLY = ("tests/ci_shard.py", "tests/ci_durations.json")
# What CI's macos job runs (.github/workflows/ci.yml; test_affected keeps them equal).
MAC = ("test_modules", "test_module_fetch", "test_update", "test_testrunner")
PATH_TOKEN = re.compile(r"[\w./-]+\.(?:py|js|mjs|css|html|json|svg|toml|sh)\b")


def rel(p):
    return str(Path(p)).replace(os.sep, "/")


def runs():
    """{run name: its file}: unittest modules (dotted) and node selftests."""
    out = {}
    for p in sorted(ROOT.glob("test_*.py")):
        if p.stem != SUITE:
            out[p.stem] = rel(p.relative_to(ROOT))
    for sub in ("corral_core", "tests/container"):
        for p in sorted((ROOT / sub).glob("test_*.py")):
            out[f"{sub.replace('/', '.')}.{p.stem}"] = rel(p.relative_to(ROOT))
    for p in sorted(ROOT.glob("selftest_*.mjs")):
        out[p.name] = p.name
    return out


def _index():
    """Importable module name -> file, for every Python file in the repo's spine."""
    # The suite module star-imports every test; a test that borrows one helper
    # from it does not depend on all of them, so it is never an edge.
    idx = {p.stem: rel(p.relative_to(ROOT)) for p in ROOT.glob("*.py") if p.stem != SUITE}
    for p in (ROOT / "tests").glob("*.py"):          # imported by stem (sys.path)
        idx.setdefault(p.stem, rel(p.relative_to(ROOT)))
    for p in (ROOT / "corral_core").glob("*.py"):
        idx["corral_core" if p.stem == "__init__" else f"corral_core.{p.stem}"] = \
            rel(p.relative_to(ROOT))
    for p in (ROOT / "testkit").glob("*.py"):
        idx["testkit" if p.stem == "__init__" else f"testkit.{p.stem}"] = rel(p.relative_to(ROOT))
    return idx


_EDGES = {}


def edges(path, idx):
    """(imports, named): the repo files one file imports, and for a test file
    the paths its source names. A named file is read, not imported, so its own
    imports are not followed (deps)."""
    if path in _EDGES:
        return _EDGES[path]
    out, named = set(), set()
    try:
        text = (ROOT / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        _EDGES[path] = (out, named)
        return _EDGES[path]
    if path.endswith(".py"):
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError:
            tree = None
        for node in ast.walk(tree) if tree else ():
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level and path.startswith("corral_core/"):
                names = [f"corral_core.{a.name}" for a in node.names]
            out |= {idx[n] for n in names if n in idx}
    name = Path(path).name
    if name.startswith(("test_", "selftest_")):
        for tok in set(PATH_TOKEN.findall(text)):
            tok = tok.lstrip("./")
            if (ROOT / tok).is_file() and tok != path and not Path(tok).name.startswith("test_"):
                named.add(rel(tok))
    _EDGES[path] = (out, named - out)
    return _EDGES[path]


def deps(path, idx):
    """{file: the file it was reached through} for everything path pulls in."""
    via, stack = {path: None}, [path]
    while stack:
        p = stack.pop()
        imports, named = edges(p, idx)
        for d in imports:
            if d not in via:
                via[d] = p
                stack.append(d)
        for d in named:
            via.setdefault(d, p)                     # a leaf: read, not imported
    return via


def select(changed):
    """{run: the changed file that picked it}. Bounded by the repo's own files."""
    changed = [rel(c) for c in changed]
    all_runs = runs()
    picked = {}
    if any(c.startswith(EVERYTHING) and not Path(c).name.startswith("test_") for c in changed):
        why = next(c for c in changed if c.startswith(EVERYTHING))
        return {r: why for r in all_runs}
    idx = _index()
    graph = {r: deps(f, idx) for r, f in all_runs.items()}
    for c in changed:
        if c in SPLIT_ONLY or c.endswith(".md") or c.startswith("docs/"):
            continue
        for r, f in all_runs.items():
            if r not in picked and (c == f or c in graph[r]):
                picked[r] = c
        if c.startswith("static/"):
            picked.setdefault("test_browser_files", c)
            picked.setdefault(UI_CHECK, c)
            for r in all_runs:
                if r.endswith(".mjs"):
                    picked.setdefault(r, c)
        if c == "hub.py":
            picked.setdefault(ROUTE_CHECK, c)
    return picked


def mac_needed(changed):
    """(needed, why) for CI's macOS job. "No" has to be earned: every changed
    file must be one the graph accounts for, and none may reach a MAC run.
    select() stays silent about a file it does not know, which is fine for a
    hint and wrong for a gate, so here an unknown file means yes."""
    changed = [rel(c) for c in changed]
    if not changed:
        return True, "no changed files found, so nothing can be ruled out"
    if "tests/affected.py" in changed:
        return True, "tests/affected.py makes this decision"
    picked = select(changed)
    for r in MAC:
        if r in picked:
            return True, f"{picked[r]} reaches {r}"
    idx, all_runs = _index(), runs()
    known = {f"{SUITE}.py", *SPLIT_ONLY, *all_runs.values()}
    for f in all_runs.values():
        known |= set(deps(f, idx))
    for c in changed:
        if not (ROOT / c).is_file():
            return True, f"{c} is gone, so what used it cannot be told"
        # Prose is docs/ and the top-level *.md only: test_update reads a skill's.
        prose = c.startswith("docs/") or (c.endswith(".md") and "/" not in c)
        if not (c in known or c.startswith("static/") or prose):
            return True, f"no test accounts for {c}"
    return False, f"none of {len(changed)} changed files reaches " + ", ".join(MAC)


def changed_files(base):
    """Committed since base, staged, unstaged, untracked; deletions count."""
    def git(*a):
        r = subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)
        return r.stdout.split("\n") if r.returncode == 0 else []
    files = set(git("diff", "--name-only", f"{base}...HEAD"))
    files |= set(git("diff", "--name-only", "HEAD"))
    files |= set(git("ls-files", "--others", "--exclude-standard"))
    return sorted(f for f in files if f)


def run(picked):
    """Run the picked tests against a scratch state dir; the exit code is the worst."""
    env = dict(os.environ, CORRAL_LIGHT_STATE=tempfile.mkdtemp(prefix="corral-affected-"))
    env.pop("CC_OBS_TOKENS_FILE", None)              # tests never bill the live ledger
    rc = 0
    mods = sorted(r for r in picked if not r.endswith(".mjs"))
    if mods:
        rc = subprocess.run([sys.executable, "-m", "unittest", *mods], cwd=ROOT, env=env).returncode
    for r in sorted(r for r in picked if r.endswith(".mjs")):
        rc = max(rc, subprocess.run(["node", r], cwd=ROOT, env=env).returncode)
    return rc


def main(argv):
    base = "origin/master"
    args, why, go, mac = [], False, False, False
    it = iter(argv)
    for a in it:
        if a == "--base":
            base = next(it, base)
        elif a == "--why":
            why = True
        elif a == "--run":
            go = True
        elif a == "--mac":
            mac = True
        else:
            args.append(a)
    changed = args or changed_files(base)
    if mac:
        need, because = mac_needed(changed)
        print(f"{'yes' if need else 'no'}\t{because}")
        return 0
    picked = select(changed)
    if f"{SUITE}.py" in changed:
        print(f"# {SUITE}.py: the suite itself; run the class you changed as "
              f"{SUITE}.<Class> (running the module runs every test)", file=sys.stderr)
    split = [c for c in changed if c in SPLIT_ONLY]
    if split:
        print(f"# {', '.join(split)}: decides which CI shard a test lands on, never "
              f"whether it passes; picks nothing", file=sys.stderr)
    if not picked:
        print("# nothing to run for: " + (", ".join(changed) or "no changes"), file=sys.stderr)
        return 0
    for r in sorted(picked):
        print(f"{r}\t<- {picked[r]}" if why else r)
    return run(picked) if go else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
