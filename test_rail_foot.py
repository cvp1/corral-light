#!/usr/bin/env python3
"""The bottom-left buttons, laid out by a real browser with the real
style.css: inside their rail and at least GAP apart, wide and folded, at
every text size, connected or not.

Why: that row has filled up more than once. Each new button passed its own
test and pushed the last one off the edge, and only a person saw it.

    python3 -m unittest test_rail_foot        (needs Chrome; skipped without)
"""
import html
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME = next((c for c in map(shutil.which, ("google-chrome", "chromium", "chrome")) if c),
              MAC if Path(MAC).exists() else None)
GAP = 6
SIZES = (0.9, 1, 1.15, 1.45)                    # the Appearance menu's ends and middle

SCRIPT = """
const app = document.querySelector('.app'), foot = document.querySelector('.foot'), bad = [];
document.querySelector('#themes').innerHTML = '<button class="appearance"><span class="theme-mark">' +
  '<span></span><span></span><span></span></span><span class="appearance-chevron">⌃</span></button>';
let seen = 0;
for (const shut of [false, true]) for (const size of SIZES) for (const conn of ['live', 'reconnecting…']) {
  app.classList.toggle('lshut', shut);
  document.documentElement.style.setProperty('--fs', size);
  document.querySelector('#conn').textContent = conn;
  const F = foot.getBoundingClientRect(), at = `${shut ? 'folded' : 'wide'} ${size} ${conn}: `;
  const b = [...foot.querySelectorAll('.conn, button')].map(e => [e.id || e.className, e.getBoundingClientRect()])
    .filter(([, r]) => r.width);
  seen = Math.max(seen, b.length);
  b.forEach(([n, r], i) => {
    if (r.left < F.left + 4 || r.right > F.right - 4) bad.push(`${at}${n} runs off the rail`);
    for (const [m, q] of b.slice(i + 1))
      if (Math.max(q.left - r.right, r.left - q.right, q.top - r.bottom, r.top - q.bottom) < GAP - .5)
        bad.push(`${at}${n} and ${m} are too close`);
  });
}
document.body.innerHTML = '<pre id="out"></pre>';
document.querySelector('#out').textContent = JSON.stringify({ seen, bad });
"""


def measure(css):
    page = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    rail = re.search(r'<aside class="rail left".*?</aside>', page, re.S).group(0)
    script = SCRIPT.replace("SIZES", json.dumps(SIZES)).replace("GAP", str(GAP))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        f = Path(d) / "foot.html"
        f.write_text(f'<!doctype html><meta charset="utf-8"><style>{css}</style><body>'
                     f'<div class="app" id="app">{rail}<main></main></div>'
                     f'<script>{script}</script>', encoding="utf-8")
        r = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu",
                            "--no-first-run", f"--user-data-dir={d}/profile",
                            "--window-size=1400,900", "--dump-dom", f.as_uri()],
                           capture_output=True, text=True, timeout=60)
    m = re.search(r'<pre id="out">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise AssertionError(f"the page did not measure itself: {r.stderr[-600:]}")
    return json.loads(html.unescape(m.group(1)))


@unittest.skipUnless(CHROME, "Chrome is not installed: the rail's layout was NOT checked")
class TheBottomLeftButtons(unittest.TestCase):
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")

    def test_they_fit_and_never_touch(self):
        got = measure(self.css)
        self.assertGreaterEqual(got["seen"], 4)
        self.assertEqual(got["bad"], [], "\n".join(got["bad"]))

    def test_the_check_sees_a_crowded_row(self):
        crowded = self.css + "\n.app .foot.foot{display:flex!important}"
        self.assertTrue(any("wide" in b for b in measure(crowded)["bad"]))


if __name__ == "__main__":
    unittest.main()
