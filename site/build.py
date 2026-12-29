#!/usr/bin/env python3
"""Build the live demo: the installed page, plus made-up agents. Usage: python site/build.py [output folder]"""
import shutil, sys
from pathlib import Path

ROOT, OUT = Path(__file__).resolve().parent.parent, Path(sys.argv[1] if len(sys.argv) > 1 else "_site")
URL, NAME = "https://quentin-drucker.github.io/pixel-office-for-ai-agents/", "Pixel Office for AI Agents"
ABOUT = "See what your AI agents are doing, and manage them like a small office. Click a worker to message, reassign, stop or fire them."
HEAD = f"""<title>{NAME}</title>
<meta name="description" content="{ABOUT}">
<meta property="og:title" content="{NAME}">
<meta property="og:description" content="{ABOUT}">
<meta property="og:type" content="website">
<meta property="og:url" content="{URL}">
<meta property="og:image" content="{URL}preview.jpg">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="icon.svg" type="image/svg+xml">
<script src="demo.js"></script>
<style>
#demo-tag {{ position: fixed; left: 14px; bottom: 14px; z-index: 5; margin: 0; padding: 8px 12px; background: var(--paper); font-size: 13px; box-shadow: 0 -2px var(--ink), 0 2px var(--ink), -2px 0 var(--ink), 2px 0 var(--ink); }}
#demo-tag a {{ display: inline-block; margin-left: 8px; padding: 5px 11px; background: var(--go); color: var(--ink); font-weight: 700; text-decoration: none; }} #demo-tag a:hover {{ background: #ffc94e; }}
body:has(#work.open) #demo-tag {{ display: none; }} body.hall #demo-tag {{ position: static; margin: 0; padding: 12px 18px; box-shadow: none; text-align: center; }}
@media (max-width: 760px) {{ #demo-tag {{ right: 14px; text-align: center; }} #demo-tag a {{ margin-top: 6px; }} main {{ padding-bottom: 96px; }} }}
</style>"""

sys.path.insert(0, str(ROOT / "skills" / "second-opinion" / "scripts"))
import codexview  # noqa: E402

page = (ROOT / "skills" / "agent-office" / "page" / "index.html").read_text(encoding="utf-8")
for old in ("<title>Agent Office</title>", '<link rel="icon" href="data:,">'):
    if page.count(old) != 1:
        sys.exit(f"The page changed: {old} should be in it once.")
page = page.replace('<link rel="icon" href="data:,">', "").replace("<title>Agent Office</title>", HEAD)
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "index.html").write_text(page, encoding="utf-8")
wing = codexview.page().decode("utf-8")
if wing.count("<head>") != 1:
    sys.exit("The Codex Wing changed: <head> should be in it once.")
(OUT / "codex.html").write_text(wing.replace("<head>", '<head>\n<script src="wing.js"></script>'), encoding="utf-8")
for name in ("demo.js", "wing.js", "icon.svg", "preview.jpg", "trailer.mp4"):
    shutil.copy(ROOT / "site" / name, OUT / name)
print(f"Built {OUT}")
