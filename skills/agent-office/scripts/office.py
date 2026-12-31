#!/usr/bin/env python3
"""Agent Office: a local page that shows this session's subagents and passes the user's requests to Claude.

  serve           run the office (keep it in the background); prints its address. Closes from its page, or by itself an hour after the
                  last tab that shows it was closed
  url             print the address of the running office (waits a few seconds for it to start)
  listen          wait for requests from the page, print one line for each, then exit; run it in the background
  status          what every agent is doing, as text
  agent ID        one agent's brief and what it did, as text
  request ID      one request in full, as JSON
  done ID [NOTE]  mark a request as carried out (--failed if it could not be); for `ask` the note is your answer.
                  NOTE - reads it from standard input
  on | off        whether the office opens by itself on this device
Options: --session ID (default: the current Claude Code session)

Reads the transcripts Claude Code writes; never changes them. The page only listens on this computer (127.0.0.1)
and every call needs the key in its address. Standard library, Python 3.8+.
"""
import argparse, base64, binascii, collections, hashlib, hmac, http.client, json, os, random, re, secrets, shutil, socketserver, stat, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
STATE = CLAUDE / "state" / "agent-office"
PAGE = Path(__file__).resolve().parent.parent / "page" / "index.html"
CODEX = next(iter(sorted(Path(__file__).resolve().parents[2].glob("*/scripts/delegate.py"))), None)  # a neighboring skill that hands jobs to Codex; optional
JOBS = Path(os.environ.get("DELEGATION_STATE_DIR") or Path.home() / ".claude" / "state" / "delegation")
QUIET, IDLE_EXIT, MAX_TEXT = 120, 3600, 4000
MAX_FILES, KEEP_FILES = 10, 30 * 86400  # with one message; and how long what you attached on the page is kept
ACTIONS, MODELS, EFFORTS = {"message", "stop", "fire", "reassign", "hire", "ask", "switch"}, {"opus", "sonnet", "haiku", "fable"}, {"medium", "high", "xhigh", "max"}
NAMES = """Juniper Biscuit Pixel Mango Olive Rocket Waffles Clover Ziggy Pepper Marble Noodle Hazel Turbo Poppy Gizmo
Maple Dumpling Comet Basil Sprout Bingo Willow Pickle Cosmo Ginger Domino Peaches Orbit Figgy Tango Mochi Banjo
Saffron Doodle Echo Truffle Pogo Nimbus Kiwi""".split()
STEP = re.compile(r"^\s*step (\d{1,2}) ?(?:/|of) ?(\d{1,2})\s*[:.,-]?\s*", re.I)  # "Step 3/8: ..."
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data: blob:; media-src blob:; "
       "base-uri 'none'; form-action 'none'")


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return default


def dial():
    """The usage dial of a neighboring orchestrate skill, for the hire form: the saved level and the one in effect. None without that skill."""
    if not (Path(__file__).resolve().parents[2] / "orchestrate" / "MODELS.md").is_file():
        return None
    levels = ["off", "lean", "balanced", "generous"]
    try:
        saved = (CLAUDE / "state" / "orchestrate.usage").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        saved = ""
    saved = saved if saved in levels else "balanced"
    used = max([0] + [x["used"] for x in (read_json(STATE / "usage.json", None) or {}).get("limits", []) if x["name"].startswith("Weekly") and x["resets"] > time.time()])
    cap = 0 if used >= 90 else 1 if used >= 70 else 3  # as in orchestrate.sh usage check
    return {"saved": saved, "level": levels[min(levels.index(saved), cap)], "used": used}


def epoch(stamp):
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, OSError, OverflowError):
        return None


def short(text, n=140):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def describe(name, i):
    """One tool call as (kind, words a person understands)."""
    file = Path(str(i.get("file_path") or i.get("notebook_path") or "a file").replace("\\", "/")).name
    if name == "Read":
        return "read", f"Reading {file}"
    if name in ("Write", "Edit", "NotebookEdit"):
        return "write", f"Writing {file}"
    if name in ("Bash", "PowerShell"):
        bare = re.sub(r"^\s*(?:(?:cd\s+(?:\"[^\"]*\"|\S+)|\$?\w+\s*=\s*(?:\"[^\"]*\"|[^\s;&]+))\s*(?:;|&&|\n|\s)\s*)+", "", str(i.get("command") or ""))
        word = re.match(r"[\w./\\-]+", bare)
        tool = f" ({re.split(r'[/' + chr(92) * 2 + ']', word.group())[-1]})" if word else ""
        return "run", short(STEP.sub("", str(i.get("description") or "")) or "Running a command" + tool)
    if name in ("Grep", "Glob"):
        return "read", short(f"Searching for {i.get('pattern', '')}")
    if name in ("WebFetch", "WebSearch"):
        return "web", short(f"Looking up {i.get('query') or i.get('url') or 'the web'}")
    if name == "Skill":
        return "other", f"Using the {i.get('skill', '')} skill"
    if name == "SubagentHandback":
        return "report", "Handing in the report"
    if "browser" in name.lower() or "chrome" in name.lower():
        return "web", "Checking a page in the browser"
    plain = {"Agent": "Briefing a new agent", "SendMessage": "Passing on a message", "TaskStop": "Stopping something", "ToolSearch": "Getting a tool ready",
             "mcp__ccd_turn__update_plan": "Updating the plan", "AskUserQuestion": "Waiting for your answer in the chat"}
    if name in plain:
        return "other", plain[name]
    return "other", f"Using {name.split('__')[-1].replace('_', ' ')}"


def changed(name, i):
    """How many lines an edit adds and removes, or nothing for other tools."""
    if name not in ("Edit", "Write"):
        return {}
    old, new = (collections.Counter(str(i.get(k) or "").splitlines()) for k in (("old_string", "new_string") if name == "Edit" else ("", "content")))
    return {"plus": sum((new - old).values()), "minus": sum((old - new).values())}


def images(e):
    """The pictures in one record, always in the same order, each with the tool call it came from ("" for one the user sent)."""
    a = e.get("attachment") if isinstance(e.get("attachment"), dict) else {}
    content = (e.get("message") or {}).get("content") if e.get("type") == "user" else a.get("prompt") if a.get("type") == "queued_command" else None  # sent while Claude was busy
    for b in content if isinstance(content, list) else []:
        if b.get("type") == "image":
            yield "", b.get("source") or {}
        elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            for x in b["content"]:
                if x.get("type") == "image":
                    yield b.get("tool_use_id") or "", x.get("source") or {}


# What a click may open. Everything else could be a program, so it is never started: the user picks an app, or sees it in its folder.
# Web pages, SVG and old Office files are left out on purpose: they can hold code.
DOCUMENTS = set(".pdf .docx .xlsx .ods .odt .odp .pptx .csv .tsv .txt .md .log .json .jsonl .yml .yaml .toml .ini .xml .css .png .jpg .jpeg .gif .webp .bmp .mp3 .wav .ogg .m4a .mp4 .webm .mov".split())
CODE = set(".py .js .mjs .cjs .ts .tsx .jsx .mdx .astro .vue .svelte .sh .ps1 .psm1 .bat .cmd .rb .go .rs .c .h .cpp .hpp .cs .java .kt .swift .php .lua .r .sql .gd .tscn .tres .glsl .mmd .tex .bib .cfg .conf .ipynb".split())
IN_COMMAND = re.compile(r'"([^"\n]{1,300}\.(?:%s))"|([^\s"\'|<>;=()]{1,300}\.(?:%s))(?![\w.])' % (("pdf|docx?|xlsx?|ods|odt|odp|pptx?|csv|tsv",) * 2), re.I)


def local(path, cwd=""):
    """A full path on this computer, or "". Never a network address: just looking at one would contact that computer."""
    p = str(path or "")
    if not p:
        return ""
    if os.name == "nt":
        p = re.sub(r"^/([a-zA-Z])/", r"\1:/", p)
    p = os.path.expanduser(p) if p.startswith("~/") else p
    p = p if os.path.isabs(p) else os.path.join(str(cwd or ""), p)
    p = os.path.normpath(p) if p and "\0" not in p else ""
    return p if os.path.isabs(p) and not p.startswith(("\\\\", "//")) and (os.name != "nt" or re.match(r"[A-Za-z]:\\", p)) else ""


def is_link(path):
    """A link or a Windows junction. OneDrive's own marks on files are neither."""
    try:
        s = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISLNK(s.st_mode) or getattr(s, "st_reparse_tag", 0) == 0xA0000003


def nearby(path):
    """The path if looking at it stays on this computer, else "": Windows drives and links can lead to another one."""
    if path and os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path[:3]) not in (2, 3, 5, 6):  # a network drive, or an unknown one
            return ""
        parts = Path(path)
        if any(is_link(p) for p in [*list(parts.parents)[::-1], parts]):  # from the root, so no link is followed
            return ""
    return path


# What the conversation shows in place. SVG is left out: opened by itself, it can run code.
MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
         ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
MAX_MEDIA = 100_000_000  # ponytail: sent in one piece, so anything bigger is a file to open; stream it in ranges if that is ever too small
LINKED = re.compile(r"\[[^\[\]\n]*\]\(((?:[^()\s]|\([^()\s]*\))+)\)")
MENTIONED = re.compile(r'(?:^|(?<=\s))@"([^"\n]{1,1000})"[ \t]*\n?')  # how the desktop app writes down a file you attached


def sent_file(path, **more):
    return {"key": hashlib.sha256(os.path.normcase(path).encode("utf-8", "replace")).hexdigest()[:16], "path": path, "name": os.path.basename(path), **more}


LINKS = DOCUMENTS | CODE | set(MEDIA)


def model_name(m):
    """claude-opus-4-1-20250805 -> Opus 4.1"""
    found = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?![\d])", str(m or ""))
    return f"{found[1].title()} {found[2]}" + (f".{found[3]}" if found[3] else "") if found else ""


# How the desktop app sums up what Claude did between two messages. Steps that show up elsewhere in the conversation are left out.
SUMS = {"Bash": "run", "PowerShell": "run", "Read": "read", "Edit": "edit", "NotebookEdit": "edit", "Write": "write", "Grep": "search", "Glob": "search", "WebSearch": "web", "WebFetch": "page",
        "Agent": "agent", "Task": "agent", "Skill": "skill", "ToolSearch": "tools"}
UNSEEN = re.compile(r"(^|__)(update_plan|TodoWrite|Task(Create|Update|List|Get)|SendUserFile|show_widget)$")
TASK_ENDED = re.compile(r"<task-id>([\w-]+)</task-id>")


def safe_name(name):
    """A file name from the page as one that is safe on every system, and only ever a name, never a path."""
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*\u200e\u200f\u202a-\u202e\u2066-\u2069]', "_", str(name))
    stem, ext = os.path.splitext(name.strip(" ."))
    stem = stem[:100].encode("utf-8", "ignore")[:180].decode("utf-8", "ignore").rstrip(" .") or "file"  # some systems count bytes
    ext = ext[:20].encode("utf-8", "ignore")[:40].decode("utf-8", "ignore").rstrip(" .")
    return ("_" if re.fullmatch(r"(?i)(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[\d¹²³])", stem.split(".")[0].strip()) else "") + stem + ext


def attachment(folder):
    """The one file in the folder of an attachment, or None if it is anything else than what `upload` made."""
    if not re.fullmatch(r"[0-9a-f]{16}", folder.name) or any(is_link(p) for p in (folder.parent.parent, folder.parent, folder)) or not folder.is_dir():
        return None
    inside = list(folder.iterdir())
    return inside[0] if len(inside) == 1 and not is_link(inside[0]) and inside[0].is_file() else None


def linked(text, folders):
    """The files on this computer that an answer links to. `ref` is the link as written."""
    out = {}
    for ref in LINKED.findall(text):
        file = re.sub(r":\d+(-\d+)?$", "", ref)  # a link can name a line
        if len(out) < 20 and ref not in out and os.path.splitext(file)[1].lower() in LINKS and not re.match(r"[a-zA-Z][\w+.-]+:", file):
            paths = [p for p in (local(unquote(file), f) for f in folders) if p]
            if paths:
                out[ref] = {"ref": ref, "paths": paths}  # which one it is, is looked up when the message is shown
    return list(out.values())


def as_shown(m):
    """One file of the conversation as it is now: what kind it is, its size, or that it is gone."""
    if "paths" in m:
        m = sent_file(next((p for p in m["paths"] if nearby(p) and os.path.isfile(p)), m["paths"][0]), ref=m["ref"])
    if "path" not in m:
        return m
    try:
        path = nearby(m["path"])
        s = os.stat(path) if path else None
    except (OSError, ValueError):
        s = None
    if not s or not stat.S_ISREG(s.st_mode):
        return {**m, "kind": "gone"}
    kind = MEDIA.get(os.path.splitext(path)[1].lower(), "") if s.st_size <= MAX_MEDIA else ""
    return {**m, "kind": kind.split("/")[0] or "file", "size": s.st_size, "v": f"{s.st_mtime_ns}-{s.st_size}"}


def windows(name):
    """A Windows program by its full path, so that a file of the same name in a project is never run instead."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, name) if name == "explorer.exe" else os.path.join(root, "System32", name)


def edits(e):
    """The files one record says were changed: (path, changed parts, "new" / "gone" / "")."""
    r = e.get("toolUseResult") if e.get("type") == "user" else None
    if not isinstance(r, dict):
        return
    if isinstance(r.get("structuredPatch"), list) and r.get("filePath"):
        if r.get("type") == "create":
            yield r["filePath"], [{"oldStart": 0, "newStart": 1, "total": len(str(r.get("content") or "").splitlines()), "lines": ["+" + x for x in str(r.get("content") or "").split("\n", 3001)[:3001]]}], "new"
        else:
            yield r["filePath"], r["structuredPatch"], ""
    diff = r.get("bashEditDiff")
    if isinstance(diff, dict):
        told = set()
        for f in diff.get("files") or []:
            told.add(f["filePath"])
            yield f["filePath"], f.get("hunks") or [], "new" if f.get("created") else "gone" if f.get("deleted") else ""
        for path in diff.get("changedFiles") or []:
            if isinstance(path, str) and path not in told:
                yield path, [], ""


class Pictures:
    """The pictures an agent looked at, or the user sent. The transcript keeps each one as it was at that moment, so no other file is ever read.
    Also the files it read or changed, with the changes as the transcript recorded them,
    and its checklist."""
    KINDS = ("image/png", "image/jpeg", "image/gif", "image/webp")
    WHO, STAMP = re.compile(rb'"type": ?"(assistant|user|progress)"'), re.compile(rb'"timestamp": ?"([^"]{10,40})"')

    def __init__(self, path):
        self.path, self.pos, self.list, self.names, self.files, self.plan = path, 0, [], {}, {}, None
        self.clock = {"t": None, "on": "think", "over": False, "turn": [0, 0], "all": [0, 0]}  # seconds spent thinking and waiting for tools

    def update(self):
        try:
            with open(self.path, "rb") as f:
                if f.seek(0, 2) < self.pos:
                    self.__init__(self.path)
                f.seek(self.pos)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    at, self.pos = self.pos, self.pos + len(line)
                    self.tick(line)
                    if b'"tool_use"' in line or b'"structuredPatch"' in line or b'"bashEditDiff"' in line or b"[ ] " in line or b"[x] " in line or b"[X] " in line or b'"type":"image"' in line or b'"type": "image"' in line:
                        try:
                            self.add(json.loads(line), at)
                        except ODD:
                            continue
        except OSError:
            pass
        return self.list

    def add(self, e, at):
        content = (e.get("message") or {}).get("content")
        for b in content if e.get("type") == "assistant" and isinstance(content, list) else []:
            if b.get("type") == "tool_use":
                file = (b.get("input") or {}).get("file_path") if b.get("name") == "Read" else None
                self.names[b.get("id")] = Path(str(file).replace("\\", "/")).name if file else "Screenshot"
                self.asked(b, e)
                if str(b.get("name")).endswith("__update_plan"):
                    self.planned(b.get("input") or {}, e)
                elif isinstance(b.get("input"), dict):
                    self.reached(b, e)
            elif b.get("type") == "text":
                self.ticked(str(b.get("text") or ""), e)
        for n, (path, hunks, how) in enumerate(edits(e)):
            f = self.file(local(path, e.get("cwd")), e, next((b.get("tool_use_id") for b in content if isinstance(b, dict) and b.get("tool_use_id")), "") if isinstance(content, list) else "")
            if f:
                lines = [x[:1] for h in hunks if "total" not in h for x in h["lines"]]
                f["plus"] += sum(h.get("total", 0) for h in hunks)
                f["plus"], f["minus"], f["how"] = f["plus"] + lines.count("+"), f["minus"] + lines.count("-"), "gone" if how == "gone" else "new" if "new" in (how, f["how"]) else "changed"
                f["at"].append((at, n))
        for n, (call, source) in enumerate(images(e)):
            if source.get("type") == "base64" and source.get("media_type") in self.KINDS:
                self.list.append({"key": f"{at}-{n}", "t": epoch(e.get("timestamp")) or 0, "call": call, "name": self.names.get(call, "Picture") if call else "Sent by you"})

    def tick(self, line):
        """Counts the time since the previous record: before something Claude wrote it was thinking, before a result a tool was running.
        A message that comes when no tool was running ends a rest, which counts for nobody. Reads the raw line, because every line of a long log passes here."""
        who = self.WHO.search(line)
        if not who or who[1] == b"progress":
            return
        mine, stamps = who[1] == b"assistant", self.STAMP.finditer(line)
        stamp = next(stamps, None)
        for stamp in stamps if mine else ():  # Claude's own words come before the time, a tool's result after it
            pass
        t = epoch(stamp[1].decode("ascii", "replace")) if stamp else None
        if not t:
            return
        c, result = self.clock, not mine and b'"tool_result"' in line
        fresh = c["over"] and not mine and not result
        gap = max(0, t - c["t"]) if c["t"] and not fresh else 0
        if fresh:
            c["turn"] = [0, 0]
        for sums in (c["turn"], c["all"]):
            sums[result] += gap
        for x in self.plan["items"] if self.plan else ():
            if x["status"] == "in_progress":
                x["spent"] = x.get("spent", 0) + gap
        c.update(t=max(t, c["t"] or 0), on="tools" if mine and b'"tool_use"' in line else "think", over=(b'"tool_use"' not in line or b'"SubagentHandback"' in line) if mine else c["over"] if result else b"[Request interrupted" in line)

    def planned(self, i, e):
        """The desktop app's checklist: the whole list, or what changed in it."""
        if isinstance(i.get("items"), list):
            spent = {x["text"]: x["spent"] for x in (self.plan or {"items": []})["items"] if "spent" in x}
            self.plan = {"intro": str(i.get("intro") or "")[:300], "items": [{"text": str(x.get("content") or "")[:200], "status": x.get("status")} for x in i["items"][:20]]}
            for x in self.plan["items"]:
                if x["text"] in spent:
                    x["spent"] = spent[x["text"]]
        elif self.plan:
            items = self.plan["items"]
            now = [x for x in items if x["status"] == "in_progress"]
            if i.get("advance"):
                following = [x for x in items if x["status"] == "pending"][:1]
                for x in now:
                    x["status"] = "completed"
                for x in following:
                    x["status"] = "in_progress"
            for n in i.get("done") or []:
                items[n - 1]["status"] = "completed"
            if i.get("start"):
                items[i["start"] - 1]["status"] = "in_progress"
        if self.plan:
            self.plan["t"] = epoch(e.get("timestamp")) or 0

    def reached(self, b, e):
        """An agent says where it is in a command's description ("Step 3/8: run the tests"), and ticks what it did in its final report."""
        at, items = STEP.match(str(b["input"].get("description") or "")), (self.plan or {"items": []})["items"]
        if b.get("name") == "SubagentHandback":
            self.ticked(str(b["input"].get("message") or ""), e, True)
        elif at and int(at[2]) == len(items) and 1 <= int(at[1]) <= len(items):
            for n, x in enumerate(items, 1):
                x["status"] = "completed" if n < int(at[1]) else "in_progress" if n == int(at[1]) else "pending"
            self.plan["t"] = epoch(e.get("timestamp")) or 0

    def ticked(self, text, e, final=False):
        """An agent's checklist, written as "- [ ] step" and "- [x] step" lines: a list with open steps is a new one, unless its steps are known."""
        found = re.findall(r"^\s*[-*] \[([ xX])\] +(.{1,300})$", text, re.M)[:20]
        if not found:
            return
        key = lambda s: re.sub(r"\W+", " ", s).strip().lower()
        items = {key(x["text"]): x for x in (self.plan or {"items": []})["items"]}
        if not (all if final else any)(key(s) in items for _, s in found):  # a final report often words its steps anew: its own list is then the one to show
            if not final and all(mark != " " for mark, _ in found):
                return  # a report with ticks in it, not a plan
            self.plan = {"intro": "", "items": [{"text": s.strip()[:200], "status": "pending"} for _, s in found]}
            items = {key(x["text"]): x for x in self.plan["items"]}
        for mark, s in found:
            if key(s) in items:
                items[key(s)]["status"] = "pending" if mark == " " else "completed"
        for x in self.plan["items"]:
            x["status"] = "completed" if x["status"] == "completed" else "pending"
        for x in [x for x in self.plan["items"] if x["status"] == "pending"][:1]:
            x["status"] = "in_progress"
        self.plan["t"] = epoch(e.get("timestamp")) or 0

    def asked(self, b, e):
        """Files a tool call reads, and documents a command names."""
        i, name = b.get("input") or {}, b.get("name")
        if name == "Read":
            self.file(local(i.get("file_path"), e.get("cwd")), e, b.get("id"))
        elif name in ("Bash", "PowerShell"):
            for m in list(IN_COMMAND.finditer(str(i.get("command") or "")[:20000]))[:8]:
                path = nearby(local(m[1] or m[2], e.get("cwd")))
                if path and os.path.isfile(path):
                    self.file(path, e, b.get("id"))

    def file(self, path, e, call):
        if not path:
            return None
        f = self.files.setdefault(os.path.normcase(path), {"key": hashlib.sha256(os.path.normcase(path).encode("utf-8", "replace")).hexdigest()[:16], "path": path, "name": os.path.basename(path), "how": "read", "plus": 0, "minus": 0, "calls": [], "at": []})
        f["t"] = epoch(e.get("timestamp")) or 0
        f["calls"] = [c for c in f["calls"] if c != call][-39:] + [call or ""]
        return f

    def changes(self, key):
        """Every recorded change to a file on the list, newest first."""
        f = next((f for f in self.files.values() if f["key"] == key), None)
        if not f:
            return None
        out, room = [], 3000
        try:
            with open(self.path, "rb") as log:
                for at, n in reversed(f["at"]):
                    if room <= 0:
                        break
                    log.seek(at)
                    e = json.loads(log.readline())
                    _, hunks, how = list(edits(e))[n]
                    parts = []
                    for h in hunks:
                        if room <= 0:
                            room = -1
                            break
                        parts.append({"old": h.get("oldStart") or 0, "new": h.get("newStart") or 0, "lines": [str(x)[:400] for x in h["lines"][:max(0, room)]]})
                        room -= len(h["lines"])
                    out.append({"t": epoch(e.get("timestamp")) or 0, "how": how, "parts": parts})
        except (OSError, IndexError, *ODD):
            pass
        return {"path": f["path"], "changes": out, "more": len(f["at"]) - len(out), "cut": room < 0}

    def one(self, key):
        """(kind, bytes) of a picture from the list; None for anything else."""
        if not any(p["key"] == key for p in self.list):
            return None
        at, n = map(int, key.split("-"))
        try:
            with open(self.path, "rb") as f:
                f.seek(at)
                source = list(images(json.loads(f.readline())))[n][1]
            data = base64.b64decode(source["data"], validate=True) if source.get("type") == "base64" and source.get("media_type") in self.KINDS else b""
            return (source["media_type"], data) if data else None
        except (OSError, IndexError, binascii.Error, *ODD):
            return None


def typed(e):
    """What the user typed into the chat, if this record holds that: at once, or while Claude was busy."""
    a = e.get("attachment") if isinstance(e.get("attachment"), dict) else {}
    waited = e.get("type") == "attachment" and a.get("type") == "queued_command"
    if not waited and e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary"):
        return ""
    origin = (a if waited else e).get("origin")
    if waited and not origin or isinstance(origin, dict) and origin.get("kind") != "human":
        return ""
    said = a.get("prompt") if waited else (e.get("message") or {}).get("content")
    parts = [said] if isinstance(said, str) else [b.get("text", "") for b in said or [] if isinstance(b, dict) and b.get("type") == "text"]
    return "\n\n".join(p.strip() for p in parts if p.strip() and not p.lstrip().startswith(("<", "[Request interrupted", "[Image:")))


ODD = (ValueError, AttributeError, TypeError, LookupError, RecursionError)  # what a record of an unknown shape can cause


class Transcript:
    """Follows one transcript, reading only what was added since the last look."""

    def __init__(self, path, tail=None):
        self.path, self.pos, self.events, self.steps = path, 0, [], 0
        self.work = 0  # grows with every sign of life; a stopped agent whose count grew was woken up
        self.brief = self.report = self.cwd = self.started = self.last = None
        self.got, self.replies, self.idle = [], [], 0  # messages after the brief, reports handed in, seconds asleep in between
        self.chat = []  # what the user typed in the chat, Claude's closing answers, and the files either of them sent
        self.flow, self.group = [], None  # what Claude said and did between those messages; the steps since it last said something
        self.tasks, self.fresh = {}, False  # commands in the background, and whether each still runs; fresh: Claude Code started again, which ended the earlier ones
        self.model, self.effort, self.denied = "", "", set()
        self.turn, self.prompted = 0, True  # when the current turn got its first answer, and whether one is due
        self.model_id, self.context = "", 0  # context: how many tokens the last request held
        self.home = None  # the first folder: links in the chat start there
        self.title = ""  # the chat's name, from the latest record that has one
        self.end = None  # "done" or "stopped" when the last record says so; anything newer clears it
        if tail:
            try:
                self.pos = max(0, path.stat().st_size - tail)
            except OSError:
                pass

    def update(self):
        try:
            with open(self.path, "rb") as f:
                if f.seek(0, 2) < self.pos:  # replaced by a shorter file: start over
                    self.__init__(self.path)
                f.seek(self.pos)
                for line in f:  # one at a time: a transcript can be hundreds of megabytes
                    if not line.endswith(b"\n"):
                        break  # still being written: waits for the next look
                    self.pos += len(line)
                    try:
                        self.add(json.loads(line))
                    except ODD:
                        continue  # half a line (after a tail jump) or a record of an unknown shape
                    self.events, self.got, self.replies, self.chat = self.events[-80:], self.got[-60:], self.replies[-60:], self.chat[-24:]
                    self.flow = self.flow[-200:]
        except OSError:
            pass
        return self

    def add(self, e):
        if e.get("type") == "custom-title":
            self.title = str(e.get("customTitle") or "") or self.title
            return
        t = epoch(e.get("timestamp")) or self.last or time.time()
        said = e.get("message") if isinstance(e.get("message"), dict) else {}
        for b in [said, *(said["content"] if isinstance(said.get("content"), list) else [])]:
            for k in ("id", "tool_use_id") if isinstance(b, dict) else ():
                if not isinstance(b.get(k, ""), str):
                    b[k] = ""
        mine = typed(e)
        origin = (e.get("attachment") if e.get("type") == "attachment" else e).get("origin")
        pictured = not e.get("isMeta") and isinstance(origin, dict) and origin.get("kind") == "human" and any(not call for call, _ in images(e))
        self.background(e)
        if mine or pictured:
            self.group = None
            files = [sent_file(p) for p in (local(p) for p in MENTIONED.findall(mine)) if p]
            self.chat.append({"t": t, "who": "me", "text": MENTIONED.sub(lambda m: "" if local(m[1]) else m[0], mine).strip(), "media": files})
        asleep, before = self.end, self.report
        self.cwd = e["cwd"] if isinstance(e.get("cwd"), str) else self.cwd
        self.home = self.home or self.cwd
        sent = e.get("toolUseResult") if e.get("type") == "user" else None
        if isinstance(sent, dict) and isinstance(sent.get("attachments"), list):  # SendUserFile
            files = [sent_file(p) for p in (local(a.get("path")) for a in sent["attachments"] if isinstance(a, dict) and a.get("pathValidated") is True) if p]
            if files:
                self.group = None
                self.chat.append({"t": t, "who": "them", "text": str(sent.get("caption") or ""), "media": files})
        content = (e.get("message") or {}).get("content")
        if e.get("type") == "user" and content:
            texts = [content] if isinstance(content, str) else [b.get("text", "") for b in content if b.get("type") == "text"]
            texts = [x for x in texts if x.strip() and not x.lstrip().startswith("<system-reminder")]
            if self.brief:
                self.got.extend({"t": t, "text": x} for x in texts)
            self.brief = self.brief or (texts[0] if texts else None)
            if texts:
                self.prompted = True
                self.end = "stopped" if texts[-1].startswith("[Request interrupted") else None
                self.work += self.end is None
            elif pictured and e["type"] == "user":
                self.end, self.work = None, self.work + 1
        elif e.get("type") == "assistant" and isinstance(content, list):
            self.work += 1
            if self.prompted:
                self.turn, self.prompted = t, False
            self.model, self.effort = model_name(e["message"].get("model")) or self.model, str(e.get("effort") or "") or self.effort
            use = e["message"].get("usage")
            held = sum(n for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens") for n in [use.get(k)] if type(n) is int) if isinstance(use, dict) else 0
            if held > 0:
                self.context, self.model_id = held, str(e["message"].get("model") or "")
            handed_in, self.end = self.end == "done" and bool(self.report), None
            said = "\n\n".join(b["text"] for b in content if b.get("type") == "text" and b.get("text", "").strip())
            if e["message"].get("stop_reason") == "end_turn":
                if said:
                    self.group = None
                    self.chat.append({"t": t, "who": "them", "text": said, "media": linked(said, (self.home, self.cwd))})
                self.report, self.end = self.report if handed_in else said or self.report, "done"
            self.between(e["message"], content, t)
            for b in content:
                if b.get("type") == "tool_use":
                    given = b.get("input") if isinstance(b.get("input"), dict) else {}
                    kind, text = describe(b.get("name", ""), given)
                    more = {"call": b.get("id") or "", **changed(b.get("name", ""), given)}
                    self.steps, self.end = self.steps + 1, "done" if kind == "report" else None
                    if kind == "report":
                        self.report = str(given.get("message", ""))
                    if str(b.get("name")).endswith("__show_widget"):  # drawn by the app itself, so only its name can be shown here
                        self.chat.append({"t": t, "who": "them", "text": "", "media": [{"kind": "widget", "name": str(given.get("title") or "visual").replace("_", " ")[:120]}]})
                elif b.get("type") == "text" and b.get("text", "").strip():
                    kind, text, more = "say", short(b["text"], 600), {}
                elif b.get("type") == "thinking":
                    kind, text, more = "think", "Thinking", {}
                else:
                    continue
                if not (kind == "think" and self.events and self.events[-1]["kind"] == "think"):
                    self.events.append({"t": t, "kind": kind, "text": text, **more})
        else:
            return
        if self.end == "done" and self.report and (asleep != "done" or self.report != before):
            since = self.replies[-1]["t"] if self.replies else 0
            self.replies.append({"t": t, "text": self.report, "to": [g["text"] for g in self.got if g["t"] >= since]})
        if asleep and not self.end:
            self.idle += max(0, t - self.last)
        self.started, self.last = self.started or t, t

    def between(self, m, content, t):
        """Keeps what Claude said and did on the way to its answer."""
        for b in content:
            kind = b.get("type")
            text = b.get("text" if kind == "text" else "thinking") if kind in ("text", "thinking") else None
            if kind == "tool_use" and not UNSEEN.search(str(b.get("name"))):
                name, given = str(b.get("name")), b.get("input") if isinstance(b.get("input"), dict) else {}
                if self.group is None or len(self.group["steps"]) >= 200:
                    self.group = {"t": t, "who": "did", "steps": []}
                    self.flow.append(self.group)
                path = given.get("file_path") or given.get("notebook_path")
                self.group["steps"].append({"call": b.get("id") or "", "sum": SUMS.get(name) or ("browser" if "browser" in name.lower() or "-in-chrome" in name else "other"), "text": describe(name, given)[1],
                                            **({"name": re.split(r"[\\/]", path)[-1][:120]} if isinstance(path, str) else {})})
            elif isinstance(text, str) and text.strip() and m.get("stop_reason") != "end_turn" and (kind == "text" or len(text) <= 500):  # a short thought is a remark that the app shows; a long one is not
                if self.flow and self.flow[-1].get("thought") and self.flow[-1]["thought"] == m.get("id"):
                    if kind == "text":  # said out loud after all
                        self.flow.pop()
                self.group = None
                self.flow.append({"t": t, "who": "mid", "text": text, "media": linked(text, (self.home, self.cwd)), **({"thought": m.get("id")} if kind == "thinking" else {})})

    def background(self, e):
        """Which commands run in the background, and which steps were blocked."""
        a = e["attachment"] if isinstance(e.get("attachment"), dict) else {}
        result, content = e.get("toolUseResult"), (e.get("message") or {}).get("content")
        if str(a.get("hookName")).startswith(("SessionStart:startup", "SessionStart:resume")):
            self.tasks, self.fresh = {}, True
        elif a.get("type") == "task_status" and a.get("taskType") == "local_bash" and isinstance(a.get("taskId"), str):
            self.tasks[a["taskId"]] = a.get("status") == "running"
        elif isinstance(e.get("origin") or a.get("origin"), dict) and (e.get("origin") or a["origin"]).get("kind") == "task-notification":
            note = a.get("prompt") if a else content
            for ended in TASK_ENDED.findall(note if isinstance(note, str) else "")[:1]:
                self.tasks[ended] = False
        elif e.get("type") == "user" and isinstance(result, dict):
            if isinstance(result.get("backgroundTaskId"), str):
                self.tasks[result["backgroundTaskId"]] = True
            if isinstance(result.get("task_id"), str) and "task_type" in result:
                self.tasks[result["task_id"]] = False
        if e.get("toolDenialKind") and isinstance(content, list):
            self.denied |= {b.get("tool_use_id") for b in content if isinstance(b, dict)} - {"", None}
            self.block(self.flow)

    def block(self, flow):
        for step in (s for g in flow for s in g.get("steps", ()) if s["call"] in self.denied):
            step["blocked"] = True

    def activity(self):
        e = self.events[-1] if self.events else {"kind": "think", "text": "Getting started"}
        return {"kind": "think" if e["kind"] == "say" else e["kind"], "text": short(e["text"])}


# What the user can switch the chat to on the page. Claude does it with the app's own tools, which know the current list.
CHAT_MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2")
CHAT_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def window(model):
    """How much context fits in a model, or None. Transcripts do not say, so Claude passes it on once: `office.py window`."""
    kept = read_json(STATE / "windows.json", {})
    size = kept.get(model) if isinstance(kept, dict) else None
    return size if type(size) is int and size > 0 else {"claude-opus-5-6": 400_000}.get(model)


UPDATED = 75  # how a restarted office on Windows asks for the next restart


class Office:
    def __init__(self, session):
        found = sorted((CLAUDE / "projects").glob(f"*/{session}.jsonl"))
        if not found:
            raise SystemExit(f"error: no transcript found for session {session!r}")
        self.session, self.main = session, found[0]
        self.dir = self.main.with_suffix("")
        self.lead, self.agents, self.lock = Transcript(self.main, tail=2_000_000), {}, threading.RLock()
        self.file = STATE / f"{session}.requests.json"
        self.requests = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else []
        self.heard, self.noticed = 0.0, time.time()  # noticed: up to when Claude's answers were on screen here
        self.skipped, self.before, self.earlier = self.lead.pos, None, {}
        self.led = []  # like `earlier` (its background commands), from the part before the tail: what Claude did between its messages
        with open(self.main, "rb") as f:
            first = re.search(rb'"cwd": ?("(?:[^"\\]|\\.)*")', f.read(300_000))
        self.lead.home = self.home = json.loads(first[1].decode("utf-8", "replace")) if first else None
        self.named, self.title = None, ""
        self.albums = {}
        self.over = self.closed = False  # over: another process has the requests now; closed: with the Close button

    def save(self, requests):
        """On disk first, so a failed write changes nothing."""
        if self.over:
            raise ValueError("The office is restarting. Send it again in a moment.")
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(requests), encoding="utf-8")
        os.replace(tmp, self.file)
        self.requests = requests

    def change(self, rid, **new):
        self.save([{**r, **new} if r["id"] == rid else r for r in self.requests])

    def look(self):
        with self.lock:
            for p in (self.dir / "subagents").glob("agent-*.jsonl"):
                self.agents.setdefault(p.stem[len("agent-"):], Transcript(p))
            for t in self.agents.values():
                t.update()
            return sorted(((i, t) for i, t in self.agents.items() if t.started), key=lambda x: (x[1].started, x[0]))

    def people(self):
        names = NAMES[:]
        random.Random(self.session).shuffle(names)
        now, out = time.time(), []
        for n, (aid, t) in enumerate(self.look()):
            meta = read_json(self.dir / "subagents" / f"agent-{aid}.meta.json", {})
            meta = meta if isinstance(meta, dict) else {}
            ended = [r for r in self.requests if r["agent"] == aid and r["status"] == "done" and r["action"] != "message"]
            halted = bool(ended) and ended[-1].get("work", 0) >= t.work
            silent = now - t.last > QUIET
            status = "stopped" if halted else t.end or ("done" if silent and meta.get("finished") else "quiet" if silent else "working")
            leaving = any(r["agent"] == aid and r["action"] == "fire" and r["status"] in ("queued", "seen") for r in self.requests)
            mail, reply = self.talk(aid, t)
            out.append({"id": aid, "leaving": leaving, "mail": mail, "reply": reply, "idle": t.idle, "name": names[n % len(names)] + (f" {n // len(names) + 1}" if n >= len(names) else ""),
                        "seed": int(hashlib.sha256(aid.encode()).hexdigest()[:8], 16),
                        "role": meta.get("description") or "Helper", "type": meta.get("agentType") or "",
                        "model": meta.get("model") or "", "effort": meta.get("effort") or t.effort, "runs": t.model, "context": t.context, "window": window(t.model_id), "status": status,
                        "fired": halted and ended[-1]["action"] in ("fire", "reassign") or leaving and status in ("done", "stopped"),
                        "started": t.started, "last": t.last, "steps": t.steps, "activity": t.activity()})
        return out

    def answers(self, aid, t):
        """The agent's reports, each marked if it answers a message from the page."""
        sent = [r["text"].strip() for r in self.requests if r["agent"] == aid and r["action"] == "message"]
        return [{"t": x["t"], "text": x["text"], "answer": any(s in got for s in sent for got in x["to"])} for x in t.replies]

    def notice(self, b):
        """The page showed Claude's answer of that time, so other offices need not point to it any more."""
        t = b.get("t")
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            self.noticed = max(self.noticed, min(t, time.time()))
        return {"ok": True}

    def news(self):
        said = self.said()
        return said if said and said["t"] > self.noticed else None

    def said(self):
        """Claude's closing answer in the chat, until the user writes again or Claude goes back to work."""
        last = self.lead.chat[-1] if self.lead.end == "done" and self.lead.chat else {"who": "me"}
        return {"t": last["t"], "text": short(last["text"])} if last["who"] == "them" else None

    def talk(self, aid, t):
        """Where the user's latest message to this agent is now, and the agent's latest answer."""
        answers = [a for a in self.answers(aid, t) if a["answer"]]
        reply = answers and {"t": answers[-1]["t"], "text": short(answers[-1]["text"])} or None
        m = next((r for r in reversed(self.requests) if r["agent"] == aid and r["action"] == "message"), None)
        if not m or m["status"] == "failed":
            return None, reply
        came = next((g["t"] for g in t.got if g["t"] >= m["at"] - 2 and m["text"].strip() in g["text"]), None)
        if came is None:
            waiting = {"queued": "queued", "seen": "passing"}.get(m["status"])
            return waiting or ("thinking" if time.time() - m.get("closed", 0) < 60 and t.last < m["at"] else None), reply
        if t.end or any(a["t"] > came for a in answers):
            return None, reply
        return "working" if t.events and t.events[-1]["t"] > came else "thinking", reply

    def chat_name(self):
        """The chat's name now. The app and `/rename` save it in different places, so the one that changed last wins."""
        meta = read_json(self.dir / "custom-title.json", {})
        now = (self.lead.title, str(isinstance(meta, dict) and meta.get("customTitle") or ""))
        if now != self.named:
            old = self.named or ("", "")
            self.title = now[1] if now[1] and now[1] != old[1] else now[0] or now[1]
            self.named = now
        self.title = self.title or self.opening()
        return self.title

    def opening(self):
        """How the chat began, for a chat that has no name."""
        try:
            with open(self.main, "rb") as f:
                head = f.read(300_000)
        except OSError:
            return ""
        first = Transcript(self.main)
        for line in head[:head.rfind(b"\n") + 1].splitlines():
            try:
                first.add(json.loads(line))
            except ODD:
                continue
            if first.brief and first.brief.lstrip().startswith("<"):
                first.brief = None  # a command or a note from the app, not the user's words
            if first.brief:
                return short(first.brief, 60)
        return ""

    def state(self):
        with self.lock:
            self.lead.update()
            return {"session": {"id": self.session, "project": Path(self.lead.cwd or "").name, "title": self.chat_name(), "opened": opened(saved(self.session)), "app": bool(app_link(self.session))},
                    "codex": codex_jobs(self.session), "listening": time.time() - self.heard < 5, "now": time.time(), "usage": read_json(STATE / "usage.json", None), "dial": dial(), "page": int(PAGE.stat().st_mtime),
                    "lead": {"activity": self.lead.activity(), "last": self.lead.last, "resting": self.lead.end is not None, "said": self.said(), "news": self.news(), "clock": self.album("lead", self.main).clock,
                             "model": self.lead.model, "effort": self.lead.effort, "tasks": self.running(), "context": self.lead.context, "window": window(self.lead.model_id), "modelId": self.lead.model_id, **self.switched()},
                    "switch": {"models": [[m, model_name(m)] for m in CHAT_MODELS], "efforts": CHAT_EFFORTS},
                    "attach": {"files": MAX_FILES, "size": MAX_MEDIA},  # what this office takes; an older one takes nothing
                    "agents": self.people(), "requests": [{**r, "files": [as_shown(f) for f in r["files"]]} if r.get("files") else r for n, r in enumerate(self.requests, 1)
                                                          if r["status"] in ("queued", "seen") or n > len(self.requests) - 40]}

    def agent(self, aid):
        with self.lock:
            if aid == "lead":
                t = self.lead.update()
                return {"id": aid, "brief": "", "report": t.report, "replies": [], **self.conversation(), "events": t.events,
                        "plan": self.album(aid, self.main).plan, "clock": self.album(aid, self.main).clock, "suggest": read_json(STATE / f"{self.session}.suggest.json", None)}
            t = dict(self.look()).get(aid)
            if not t:
                return None
            replies = self.answers(aid, t)
            return {"id": aid, "plan": self.album(aid, t.path).plan, "clock": self.album(aid, t.path).clock, "brief": t.brief or "", "events": t.events, "replies": [r for r in replies if r["answer"]][-20:],
                    "report": next((r["text"] for r in reversed(replies) if not r["answer"]), t.report)}

    def album(self, aid, path):
        album = self.albums.setdefault(aid, Pictures(path))
        album.update()
        return album

    def pictures(self):
        """Every picture of this chat, oldest first."""
        with self.lock:
            for aid, path in [("lead", self.main), *((i, t.path) for i, t in self.look())]:
                self.album(aid, path)
            return sorted(({"agent": aid, **p} for aid, album in self.albums.items() for p in album.list), key=lambda p: p["t"])

    def files(self):
        """Every file an agent read or changed, latest first. Call pictures() before."""
        with self.lock:
            return sorted(({"agent": aid, **{k: v for k, v in f.items() if k != "at"}} for aid, album in self.albums.items() for f in album.files.values()), key=lambda f: -f["t"])

    def changes(self, aid, key):
        with self.lock:
            if aid not in self.albums:
                self.pictures()
            return self.albums[aid].changes(key) if aid in self.albums else None

    def open_file(self, b):
        """Opens a file from the list, by its number: the page can never name a path itself."""
        with self.lock:
            if b.get("agent") not in list(self.albums):
                self.pictures()
            album = next((a for aid, a in self.albums.items() if aid == b.get("agent")), None)
            path = next((f["path"] for f in album.files.values() if f["key"] == b.get("key")), "") if album else ""
            path = path or b.get("agent") == "lead" and (self.sent(b.get("key")) or {}).get("path")
        if not path:
            raise ValueError("The office does not know this file.")
        return open_file(path, bool(b.get("show")))

    def picture(self, aid, key):
        with self.lock:
            if aid not in self.albums:  # an earlier chat that was put away in the meantime
                self.pictures()
            return self.albums[aid].one(key) if aid in self.albums else None

    def sent(self, key):
        """A file from the conversation, by its number."""
        with self.lock:
            self.lead.update()
            mine = next((f for r in self.requests for f in r.get("files", ()) if key and f["key"] == key), None)
            return as_shown(mine) if mine else next((m for part in self.conversation().values() for c in part for m in c.get("media") or () if key and m.get("key") == key), None)

    def media(self, key):
        """(kind, bytes) of a picture, video or sound that the conversation shows. Only files named there can be asked for."""
        m = self.sent(key)
        if not m or m["kind"] not in ("image", "video", "audio"):
            return None
        try:
            with open(m["path"], "rb") as f:
                return MEDIA[os.path.splitext(m["path"])[1].lower()], f.read(MAX_MEDIA)
        except OSError:
            return None

    def switched(self):
        """What the chat was just switched to: the transcript names the old model and effort until the next turn."""
        out = {}
        for r in self.requests:
            if r["action"] == "switch" and r["status"] == "done" and r.get("closed", 0) > self.lead.turn:
                out.update({"model": model_name(r["model"]), "modelId": r["model"]} if r.get("model") else {}, **({"effort": r["effort"]} if r.get("effort") else {}))
        return out

    def running(self):
        """How many commands Claude has in the background."""
        self.talked()  # reads the part before the tail once
        return sum({**({} if self.lead.fresh else self.earlier), **self.lead.tasks}.values())

    def conversation(self):
        """The messages, and what Claude said and did between them."""
        chat = self.talked()
        since = chat[0]["t"] if chat else 0
        self.lead.block(self.led)  # a step before the tail can be blocked in it
        return {"chat": chat, "flow": [{**f, "media": [as_shown(m) for m in f["media"]]} if f.get("media") else f for f in (self.led + self.lead.flow)[-200:] if f["t"] >= since]}

    def talked(self):
        """The conversation in the chat. One screenshot can fill the part of the file that the lead's transcript starts with,
        so what came before is searched once, reading only the lines that can hold a message."""
        if self.lead.pos < self.skipped:  # the file was replaced by a shorter one, which the lead's transcript has read from its start
            self.skipped, self.before, self.earlier, self.led = 0, [], {}, []
        if self.before is None:
            old, at = Transcript(self.main), 0
            old.home = self.home
            try:
                with open(self.main, "rb") as f:
                    for line in f:
                        if at >= self.skipped:
                            break
                        at += len(line)
                        if b'"end_turn"' in line or b'"human"' in line or b'"pathValidated"' in line or b"__show_widget" in line or b'"backgroundTaskId"' in line or b"<task-id>" in line or b'"task_id"' in line or b'"task_status"' in line or b'"SessionStart:' in line \
                                or not line.startswith(b'{"type":"api-') and (b'"stop_reason"' in line or b'"toolDenialKind"' in line):  # those are Claude Code's own copies of everything
                            try:
                                old.add(json.loads(line))
                            except ODD:
                                continue
                            old.chat, old.events, old.got, old.replies, old.flow = old.chat[-24:], [], [], [], old.flow[-200:]
            except OSError:
                pass
            self.before, self.earlier, self.led = old.chat, old.tasks, old.flow
        out, seen = [], set()
        for c in (self.before + self.lead.chat)[-24:]:
            seen = set() if c["who"] == "me" else seen
            files = [{**m, "again": m.get("key") in seen} if "ref" in m else m for m in map(as_shown, c.get("media", ()))]  # an answer often links to what was just sent
            seen |= {m.get("key") for m in files}
            out.append({**c, "media": files})
        return out

    def upload(self, name, size, source):
        """Keeps a file that was attached on the page, in a folder of its own. The page gets its number, and picks no path."""
        if not 0 <= size <= MAX_MEDIA:
            raise ValueError(f"That file is too big (at most {MAX_MEDIA // 1_000_000} MB).")
        folder = STATE / "files" / self.session / secrets.token_hex(8)
        if any(is_link(p) for p in (folder.parent.parent, folder.parent) if p.exists()):
            raise ValueError("The folder for attachments leads somewhere else.")
        folder.mkdir(parents=True)
        try:
            with open(folder / safe_name(name), "xb") as f:
                while size:
                    part = source.read(min(size, 1 << 20))
                    if not part:
                        raise ValueError("The file did not arrive in full.")
                    f.write(part)
                    size -= len(part)
        except (OSError, ValueError):
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return {"id": folder.name}

    def attached(self, ids):
        """The attached files with these numbers."""
        if not isinstance(ids, list) or len(ids) > MAX_FILES:
            raise ValueError(f"A message can have up to {MAX_FILES} files.")
        out = []
        for i in ids:
            found = attachment(STATE / "files" / self.session / i) if isinstance(i, str) and re.fullmatch(r"[0-9a-f]{16}", i) else None
            if not found:
                raise ValueError("An attached file is no longer there. Attach it again.")
            out.append(sent_file(str(found)))
        return out

    def ask(self, body):
        with self.lock:
            if not isinstance(body.get("action"), str) or body["action"] not in ACTIONS:
                raise ValueError("Unknown action.")
            fixed = {"ask": {"id": "lead", "name": "Claude"}, "switch": {"id": "lead", "name": "Claude"}, "hire": {"id": "hire", "name": "New hire"}}
            person = fixed.get(body["action"]) or next((a for a in self.people() if a["id"] == body.get("agent")), None)
            if not person:
                raise ValueError("That agent is not in this office.")
            r = {"id": f"r{len(self.requests) + 1}", "agent": person["id"], "name": person["name"], "action": body["action"],
                 "status": "queued", "note": "", "at": time.time()}
            for key, allowed in (("text", None), ("role", None), ("effort", CHAT_EFFORTS if body["action"] == "switch" else EFFORTS), ("model", CHAT_MODELS if body["action"] == "switch" else MODELS)):
                value = body.get(key)
                if value in (None, ""):
                    continue
                if not isinstance(value, str) or len(value) > MAX_TEXT or (allowed and value not in allowed):
                    raise ValueError(f"That {key} is not valid (text can be up to {MAX_TEXT} characters).")
                r[key] = value
            if body.get("files") and r["action"] in ("message", "ask"):
                r["files"] = self.attached(body["files"])
                if r["action"] == "message" and not r.get("text", "").strip():
                    r["text"] = "Look at what I attached."  # an agent's answer is matched to the words it got
            if r["action"] == "switch":
                if not r.get("model") and not r.get("effort"):
                    raise ValueError("Choose a model or an effort first.")
                r["text"] = " and ".join(x for x in (r.get("model") and "model " + model_name(r["model"]), r.get("effort") and "effort " + r["effort"]) if x)
            if r["action"] in ("message", "ask", "hire") and not r.get("text", "").strip() and not r.get("files"):
                raise ValueError("Write a message first.")
            if r["action"] == "fire" and person["leaving"]:
                raise ValueError(f"{person['name']} is already leaving.")
            if r["action"] == "fire" and person["status"] in ("done", "stopped"):  # nothing to stop, so no need to wait for Claude
                r.update(status="done", note="Had already finished.", closed=time.time(), work=self.agents[person["id"]].work)
            self.save(self.requests + [r])
            return {"id": r["id"]}

    def take(self):
        """New requests for Claude. They stay new until `seen`, so a listener that dies loses nothing."""
        with self.lock:
            new = [r for r in self.requests if r["status"] == "queued"]
            self.heard = time.time() + (120 if new else 0)  # the listener ends to wake Claude, who starts the next one
            return new

    def seen(self, body):
        with self.lock:
            if any(r["id"] == body.get("id") and r["status"] == "queued" for r in self.requests):
                self.change(body["id"], status="seen")
            return {}

    def close(self, body):
        with self.lock:
            r = next((r for r in self.requests if r["id"] == body.get("id")), None)
            if not r:
                raise ValueError("No such request.")
            t = dict(self.look()).get(r["agent"])
            self.change(r["id"], status="failed" if body.get("failed") else "done", note=str(body.get("note") or "").strip()[:MAX_TEXT] if r["action"] == "ask" else short(body.get("note"), 300),
                        closed=time.time(), work=t.work if t else 0)
            return {}


def handler(office, key, used):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(data))),
                         ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"), ("Content-Security-Policy", CSP)):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            # Host: stops a website that points its own name at this computer. Key: stops everything else local.
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.reply(403, {"error": "Wrong address."})
            elif self.command == "GET" and re.fullmatch(r"/api/hello\?[0-9a-f]{32}", self.path):
                self.reply(200, {"proof": proof(key, port, self.path[-32:])})  # needs no key: it shows that this is the office
            elif self.path != "/" and not hmac.compare_digest((self.headers.get("X-Office-Key") or "").encode(), key.encode()):
                self.reply(403, {"error": "Missing or wrong key."})
            else:
                if not self.path.endswith("?peek") and self.path not in ("/api/take", "/api/seen"):  # another office's look and Claude's listener do not keep this one open
                    used[0] = time.time()
                return True

        def do_GET(self):
            if not self.allowed():
                return
            path, _, query = self.path.partition("?")
            if path == "/":
                return self.reply(200, PAGE.read_bytes(), "text/html")
            if path not in ("/api/state", "/api/agent", "/api/offices", "/api/history", "/api/pictures", "/api/picture", "/api/media", "/api/changes"):
                return self.reply(404, {"error": "Not found."})
            asked = {k: v[0] for k, v in parse_qs(query).items()}
            try:
                room = look_back(asked["past"]) if "past" in asked else office
            except (OSError, ValueError):
                return self.reply(404, {"error": "That office is no longer stored."})
            if path == "/api/state":
                return self.reply(200, {**room.state(), "settings": settings(office.session)})
            if path == "/api/history":
                return self.reply(200, {"history": history()})
            if path == "/api/offices":
                return self.reply(200, {"offices": all_offices(office, {"port": self.server.server_address[1], "key": key}), "settings": settings(office.session), "page": int(PAGE.stat().st_mtime)})
            if path == "/api/pictures":
                return self.reply(200, {"pictures": room.pictures(), "files": room.files()})
            if path == "/api/changes":
                found = room.changes(asked.get("agent", ""), asked.get("key", ""))
                return self.reply(200, found) if found else self.reply(404, {"error": "No such file."})
            if path == "/api/picture":
                found = room.picture(asked.get("agent", ""), asked.get("key", ""))
                return self.reply(200, found[1], found[0]) if found else self.reply(404, {"error": "No such picture."})
            if path == "/api/media":
                found = room.media(asked.get("key", ""))
                return self.reply(200, found[1], found[0]) if found else self.reply(404, {"error": "No such file."})
            if path == "/api/agent":
                found = room.agent(asked.get("id", ""))
                return self.reply(200 if found else 404, found or {"error": "No such agent."})

        def do_POST(self):
            if not self.allowed():
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                path, _, query = self.path.partition("?")
                if path == "/api/upload":
                    return self.reply(200, office.upload(parse_qs(query).get("name", [""])[0], size, self.rfile))
                if not 0 <= size <= 65536:
                    raise ValueError("Too long.")
                body = json.loads(self.rfile.read(size) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("Not a request.")
                if self.path == "/api/close":
                    office.closed = True
                    self.reply(200, {"ok": True})
                    return threading.Thread(target=self.server.shutdown).start()  # from a thread: it waits for the server's loop to end
                act = {"/api/request": office.ask, "/api/take": lambda b: office.take(),
                       "/api/usage": lambda b: check_usage(), "/api/setting": lambda b: set_setting(office.session, b), "/api/noticed": office.notice, "/api/seen": office.seen, "/api/done": office.close, "/api/open": lambda b: open_chat(b.get("past") or office.session), "/api/folder": lambda b: open_folder((look_back(b["past"]) if isinstance(b.get("past"), str) else office).lead), "/api/codex": lambda b: open_wing(b.get("past") or office.session),
                       "/api/file": lambda b: (look_back(b["past"]) if isinstance(b.get("past"), str) else office).open_file(b)}.get(self.path)
                self.reply(200, act(body)) if act else self.reply(404, {"error": "Not found."})
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            except OSError:
                self.reply(500, {"error": "The office could not save that. Try again."})
    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows that flag would share a port in use

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # HTTPServer also looks up this computer's name: half a minute on a Mac
        self.server_name, self.server_port = self.server_address[:2]


def proof(key, port, nonce):
    return hmac.new(key.encode(), f"agent-office {port} {nonce}".encode(), hashlib.sha256).hexdigest()


def fetch(port, path, data=None, headers={}, timeout=10):
    # Not urllib: that loads the computer's certificates for every call. This also ignores proxies and redirects.
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request("GET" if data is None else "POST", path, data, headers)
        r = c.getresponse()
        body = r.read(8_000_000)
    finally:
        c.close()
    if r.status != 200:
        raise Refused(body)
    return json.loads(body)


class Refused(OSError):
    """The office answered, but with an error."""


def call(info, path, body=None, timeout=10):
    """Ask a running office. It proves that it knows the key before the key is sent: after an office
    closes, any other program can end up on its port."""
    nonce = secrets.token_hex(16)
    answer = fetch(info["port"], "/api/hello?" + nonce, timeout=timeout)
    if not hmac.compare_digest(str(answer["proof"]).encode(), proof(info["key"], info["port"], nonce).encode()):
        raise ValueError("Something else is using that port.")
    return fetch(info["port"], path, None if body is None else json.dumps(body).encode(), {"X-Office-Key": info["key"]}, timeout)


def running(session):
    info = saved(session)
    try:
        if info and call(info, "/api/state")["session"]["id"] == session:
            return info
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        pass


def saved(session, folder=None):
    info = read_json((folder or STATE) / f"{session}.json", None)
    good = isinstance(info, dict) and isinstance(info.get("key"), str) and isinstance(info.get("port"), int) and 0 < info["port"] < 65536
    return info if good else None


gone = {}  # session -> (when its address was written, when to try again); a closed port takes seconds to say so
latest, asking, askers = {}, {}, ThreadPoolExecutor(32)  # what each office last showed, and the looks still under way


def peek(session):
    """What another chat's office shows right now, or None if it is closed."""
    wrote = None
    try:
        wrote = (STATE / f"{session}.json").stat().st_mtime
        info = saved(session)
        if not info or gone.get(session, (0, 0))[0] == wrote and time.time() < gone[session][1]:
            return None
        s = call(info, "/api/state?peek", timeout=3)
        if s["session"]["id"] == session:
            return summary(s, info)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        pass
    gone[session] = (wrote, time.time() + 15)


def summary(s, info):
    return {"id": s["session"]["id"], "title": s["session"]["title"], "project": s["session"]["project"], "url": address(info),
            "now": s["now"], "lead": s["lead"], "codex": s.get("codex"), "agents": [{k: a.get(k) for k in ("id", "name", "seed", "status", "activity", "last")} for a in s["agents"] if not a["fired"]]}


def all_offices(office, info):
    """Every open office on this computer. Their addresses hold their keys: whoever has one office's key can reach them all."""
    files = [p for p in STATE.glob("*.json") if re.fullmatch(r"[\w-]{8,64}", p.name[:-5]) and p.name[:-5] != office.session]
    def written(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0
    others = [p.name[:-5] for p in sorted(files, key=written, reverse=True)]  # the newest are the likeliest to be open
    with office.lock:  # one look per office at a time, however many pages ask
        for i in others:
            if i not in asking or asking[i].done():
                asking[i] = askers.submit(peek, i)
        looks = {i: asking[i] for i in others}
    # An open office answers in milliseconds, a closed port takes Windows two seconds. Late answers count at the page's next look.
    # One that was closed is asked again now and then, but nobody waits for it.
    wait([look for i, look in looks.items() if i not in gone or gone[i][0] != written(STATE / f"{i}.json")], timeout=1.5)
    for i, look in looks.items():
        if look.done():
            latest[i] = look.result()
    found = [latest[i] for i in others if latest.get(i)]
    return sorted([{**summary(office.state(), info), "here": True}, *found], key=lambda o: (o["title"].lower(), o["id"]))


def has_codex():
    """Codex keeps its settings in this folder once it has been used on a computer."""
    return CODEX is not None and Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").is_dir()


def codex_jobs(session):
    """The jobs this chat gave to Codex, for its desk here; None if this computer has no Codex, so there is no desk."""
    if not has_codex():
        return None
    jobs, now = [], []
    for f in (JOBS / "runs").glob("*/chat"):
        try:
            if f.read_text(encoding="utf-8").strip() != session:
                continue
            jobs.append(f.parent.name)
            if not (f.parent / "done").exists() and time.time() - (f.parent / "live").stat().st_mtime < 30:  # touched every second while it runs
                meta = read_json(f.parent / "meta.json", {})
                now.append(str(isinstance(meta, dict) and meta.get("title") or "A job from Claude"))
        except (OSError, ValueError):
            continue
    return {"jobs": len(jobs), "running": now}


def open_wing(session):
    """The address of the Codex Wing, at this chat's jobs. It is opened if it is closed."""
    if not has_codex() or not isinstance(session, str) or not re.fullmatch(r"[\w-]{8,64}", session):
        raise ValueError("There is no Codex Wing on this computer.")
    started, until = None, time.time() + 20  # the page waits 30 seconds
    while time.time() < until:
        info = saved("codex-view", JOBS)
        try:
            call(info, "/api/state", timeout=5)  # a real call, so a wing that was about to close for lack of use stays open
            return {"url": f"{address(info)}&chat={session}"}
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            pass
        if not started:
            started = subprocess.Popen([sys.executable, str(CODEX), "view"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
        elif started.poll():  # it ended with an error
            break
        time.sleep(0.25)
    raise ValueError("The Codex Wing did not open. Try again.")


def opened(info):
    times = (info or {}).get("opened")
    return [t for t in times if isinstance(t, (int, float))] if isinstance(times, list) else []


def app_folders():
    """Where the Claude desktop app keeps its list of chats. Not documented, so nothing may depend on finding it."""
    home, env = Path.home(), os.environ
    return [*Path(env.get("LOCALAPPDATA") or home / "none", "Claude-Data").glob("*"), Path(env.get("APPDATA") or home / "none", "Claude"),
            home / "Library" / "Application Support" / "Claude", home / ".config" / "Claude"]


app_chats, app_seen = {}, [0.0]  # chat ID -> the app's own ID for it


def app_link(session):
    """The address that opens this chat in the desktop app, or None if the app does not know it (a terminal chat)."""
    if session not in app_chats and time.time() - app_seen[0] > 30:
        app_seen[0] = time.time()
        for f in (f for d in app_folders() for f in d.glob("claude-code-sessions/*/*/local_*.json")):
            chat = read_json(f, {})
            if isinstance(chat, dict) and isinstance(chat.get("cliSessionId"), str) and re.fullmatch(r"local_[\w-]{8,64}", f.stem):
                app_chats[chat["cliSessionId"]] = f.stem
    return f"claude://claude.ai/epitaxy/{app_chats[session]}" if session in app_chats else None


def launch(link):
    if os.name == "nt":
        os.startfile(link)
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", link], check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def editor():
    """A code editor that is installed, for files that the computer would run instead of show."""
    for name, shown in (("code", "Microsoft VS Code/Code.exe"), ("cursor", "cursor/Cursor.exe")):
        if os.name == "nt":
            for base in (os.environ.get("LOCALAPPDATA", "") + "/Programs", os.environ.get("ProgramFiles", "")):
                if os.path.isabs(base) and Path(base, shown).is_file():
                    return [str(Path(base, shown))]
        elif shutil.which(name):
            return [shutil.which(name)]
    return [windows("notepad.exe")] if os.name == "nt" else ["open", "-t"] if sys.platform == "darwin" else []


def open_file(path, show=False):
    """Documents open in the user's own app, code in an editor. Nothing is ever run."""
    real = nearby(local(path)) if os.name == "nt" else local(os.path.realpath(path))
    if not real or not os.path.isfile(real):
        raise ValueError("This file is no longer there, or it is on another computer.")
    kind, start = os.path.splitext(real)[1].lower(), lambda *a: subprocess.Popen(a[0] if len(a) == 1 else a, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if show or kind not in DOCUMENTS | CODE or kind in CODE and not editor():
            if os.name == "nt":  # both take the rest of the line as it is; a Windows file name cannot hold a quote
                start(f'"{windows("explorer.exe")}" /select,"{real}"' if show else f'"{windows("rundll32.exe")}" shell32.dll,OpenAs_RunDLL {real}')
            else:
                start("open", "-R", real) if sys.platform == "darwin" else start("xdg-open", os.path.dirname(real))
            return {"ok": True, "how": "folder" if show or os.name != "nt" else "ask"}
        if kind in CODE:
            start(*editor(), real)
            return {"ok": True, "how": "editor"}
        try:
            launch(real)
        except OSError:  # no app is set for this kind
            if os.name != "nt":
                raise
            start(f'"{windows("rundll32.exe")}" shell32.dll,OpenAs_RunDLL {real}')
            return {"ok": True, "how": "ask"}
        return {"ok": True, "how": "app"}
    except (OSError, subprocess.SubprocessError):
        raise ValueError("The file could not be opened.")


def open_folder(chat):
    """The folder that a chat works in, in the file manager."""
    path = local(chat.cwd or "")
    path = nearby(path) if os.name == "nt" else path
    if not path or not os.path.isdir(path):
        raise ValueError("This folder is no longer there, or it is on another computer.")
    try:
        subprocess.Popen(f'"{windows("explorer.exe")}" "{path}"' if os.name == "nt" else ["open" if sys.platform == "darwin" else "xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        raise ValueError("The folder could not be opened.")
    return {"ok": True}


def open_chat(session):
    link = app_link(session) if isinstance(session, str) else None
    if not link:
        raise ValueError("The Claude app does not know this chat.")
    try:
        launch(link)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("The Claude app could not be opened.")
    return {"ok": True}


visited, history_lock, summaries = {}, threading.Lock(), {}


def look_back(session):
    """The office of an earlier chat, to look at only: requests are never taken for it."""
    if not re.fullmatch(r"[\w-]{8,64}", session) or not any((CLAUDE / "projects").glob(f"*/{session}.jsonl")):
        raise ValueError("unknown")
    while len(visited) > 4:
        visited.pop(next(iter(visited)), None)
    return visited.setdefault(session, Office(session))


def history():
    """Every chat on this computer that had agents or an office, newest first. Claude Code deletes old chats
    (after 30 days, unless set otherwise), so a short summary of each is kept in history.json."""
    with history_lock:
        file = STATE / "history.json"
        kept = read_json(file, {})
        known = newest(kept, summaries)
        temp, out = Path(tempfile.gettempdir()).resolve(), {k: {**v, "stored": False} for k, v in known.items()}
        for main in (CLAUDE / "projects").glob("*/*.jsonl"):
            session, team = main.stem, list((main.with_suffix("") / "subagents").glob("agent-*.jsonl"))
            if not re.fullmatch(r"[\w-]{8,64}", session) or not team and not (STATE / f"{session}.json").exists():
                continue
            try:
                stamp = [max(p.stat().st_mtime for p in [main, *team]), len(team)]
                if known.get(session, {}).get("stamp") != stamp:
                    summaries[session] = {**look_at(session), "stamp": stamp}
                e = {**summaries.get(session, known.get(session)), "stored": True}
            except (OSError, SystemExit, *ODD):
                continue
            if e["folder"] and temp in Path(e["folder"]).parents:  # a test run, not one of the user's projects
                summaries.pop(session, None)
                out.pop(session, None)
            else:
                out[session] = e
        keep = dict(sorted(out.items(), key=lambda x: -x[1]["last"])[:300])
        plain = {k: {n: v for n, v in e.items() if n != "stored"} for k, e in keep.items()}
        if plain != kept:
            plain = newest(read_json(file, {}), plain)  # another chat's office may have written meanwhile
            try:
                part = file.with_suffix(f".{os.getpid()}.tmp")
                part.write_text(json.dumps(plain), encoding="utf-8")
                os.replace(part, file)
            except OSError:
                pass  # tried again next time
        return [{k: v for k, v in e.items() if k not in ("stamp", "folder")} for e in keep.values()]


def newest(*books):
    """Joins summaries, the latest of each chat. Entries that are not whole are left out and made again."""
    out, number = {}, (int, float)
    for book in books:
        for k, e in book.items() if isinstance(book, dict) else ():
            try:
                whole = (all(isinstance(e[n], str) for n in ("id", "title", "project", "folder")) and all(isinstance(e[n], number) for n in ("first", "last"))
                         and isinstance(e["stamp"][0], number) and all(isinstance(a["role"], str) and isinstance(a["seed"], int) for a in e["agents"]))
            except (TypeError, KeyError, IndexError):
                whole = False
            if whole and (k not in out or e["stamp"][0] >= out[k]["stamp"][0]):
                out[k] = e
    return out


def look_at(session):
    o = Office(session)
    s = o.state()
    reports = {i: t.report for i, t in o.agents.items()}
    team = [{**{k: a[k] for k in ("id", "name", "seed", "role", "status")}, "found": short(reports.get(a["id"]), 240)} for a in s["agents"]]
    began = [a["started"] for a in s["agents"]] + s["session"]["opened"]
    last = s["lead"]["last"] or o.main.stat().st_mtime
    return {"id": session, "title": s["session"]["title"], "project": s["session"]["project"], "folder": o.lead.cwd or "",
            "first": min(began + [last]), "last": last, "agents": team}


def only_one(session):
    """Holds a lock for as long as this process lives; None if another office for this session has it."""
    f = open(STATE / f"{session}.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()


def wait_for(session):
    for _ in range(20):
        info = running(session)
        if info:
            return info
        time.sleep(0.4)
    raise SystemExit("error: the office is not running. Start it with: office.py serve")


def address(info):
    return f"http://127.0.0.1:{info['port']}/#k={info['key']}"


SWITCHES = ("motion", "talk", "intro", "suggest", "others", "battery", "pixels")  # all on unless switched off, but for the pixel-art cursors


def settings(session):
    """What the user set for all offices on this computer, and what differs in this one."""
    kept = read_json(STATE / "prefs.json", None)
    kept = kept if isinstance(kept, dict) else {}
    chats = kept.get("chats") if isinstance(kept.get("chats"), dict) else {}
    good = lambda d: {k: v for k, v in d.items() if fits(k, v)} if isinstance(d, dict) else {}
    return {"all": {**dict.fromkeys(SWITCHES, True), "pixels": False, "volume": 60, **good(kept.get("all")), "opens": not (STATE / "off").exists()}, "here": good(chats.get(session))}


def fits(name, value):
    return isinstance(value, bool) if name in SWITCHES else name == "volume" and type(value) is int and 0 <= value <= 100


def set_setting(session, b):
    """Keeps one setting, for all offices or only for this one. No value: this office follows the shared one again."""
    name, value, everywhere = b.get("name"), b.get("value"), b.get("all") is True
    STATE.mkdir(parents=True, exist_ok=True)
    if everywhere and name == "opens" and isinstance(value, bool):
        (STATE / "off").unlink(missing_ok=True) if value else (STATE / "off").touch()
        return settings(session)
    if not isinstance(name, str) or not (fits(name, value) or value is None and not everywhere and (name in SWITCHES or name == "volume")):
        raise ValueError("There is no such setting.")
    # ponytail: two offices saving in the same instant could lose one click; add a lock file if that ever happens
    with setting:
        kept = read_json(STATE / "prefs.json", None)
        kept = kept if isinstance(kept, dict) else {}
        chats = kept.get("chats") if isinstance(kept.get("chats"), dict) else {}
        mine = kept.get("all") if everywhere else chats.pop(session, None)
        mine = {k: v for k, v in (mine if isinstance(mine, dict) else {}).items() if k != name}
        if value is not None:
            mine[name] = value
        if everywhere:
            kept["all"] = mine
        elif mine:
            chats[session] = mine
        kept["chats"] = dict(list(chats.items())[-300:])
        tmp = STATE / f"prefs.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(tmp, STATE / "prefs.json")
    return settings(session)


setting = threading.Lock()


def keep_usage(limits):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / f"usage.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"t": time.time(), "limits": limits}), encoding="utf-8")
    os.replace(tmp, STATE / "usage.json")


def read_usage(text, now):
    """The limits in what Claude Code's own /usage prints: "Current session: 62% used · resets Dec 28, 2:10pm (America/Los_Angeles)", in this computer's time."""
    limits = []
    for name, percent, day, year, hour, minute, half in re.findall(r"^Current (session|week[^:\n]*): (\d{1,3})% used(?:[^\n]*?resets (?:([A-Z][a-z]{2} \d{1,2}), (?:(\d{4}), )?)?(\d{1,2})(?::(\d\d))?([ap]m))?", text, re.M):
        when = None
        if hour:
            today = datetime.fromtimestamp(now)
            try:
                d = datetime(int(year or today.year), "JanFebMarAprMayJunJulAugSepOctNovDec".index(day[:3]) // 3 + 1 if day else today.month, int(day[4:]) if day else today.day, int(hour) % 12 + 12 * (half == "pm"), int(minute or 0))
                when = d.timestamp() + (86400 if not day and d.timestamp() < now else 0)
            except ValueError:
                pass
        limits.append({"name": "5-hour limit" if name == "session" else "Weekly" + "".join(", " + x for x in re.findall(r"\((.+)\)", name)), "used": min(100, int(percent)), "resets": when})
    return limits[:6]


USAGE_EVERY, checking = 300, threading.Lock()


def check_usage(least=20):
    """Asks Claude Code itself, which answers without any AI. Should a version ever start a turn for this, that would cost usage: then never again."""
    with checking:
        last, never = read_json(STATE / "usage.json", None) or {}, STATE / "usage.off"
        if time.time() - last.get("t", 0) < least:
            return last
        exe = os.environ.get("CLAUDE_CODE_EXECPATH")
        exe = exe if exe and os.path.isfile(exe) else shutil.which("claude")
        if not exe or never.exists():
            raise ValueError("Claude Code cannot report your usage here.")
        try:
            out = subprocess.run([exe, "-p", "/usage", "--safe-mode", "--output-format", "json", "--no-session-persistence", "--model", "haiku", "--max-turns", "1"], cwd=str(STATE), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            said = json.loads(out.decode("utf-8", "replace"))
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError("Could not check just now. Try again in a minute.") from None
        if not isinstance(said, dict) or said.get("num_turns") or said.get("total_cost_usd"):
            never.touch()
            raise ValueError("Claude Code cannot report your usage here.")
        limits = read_usage(str(said.get("result") or ""), time.time())
        if not limits:
            raise ValueError("Claude Code did not say how much is left.")
        keep_usage(limits)
        return read_json(STATE / "usage.json", None)


def serve(session):
    STATE.mkdir(parents=True, exist_ok=True)
    lock = only_one(session)
    if not lock:
        return print(address(wait_for(session)))
    office = Office(session)
    old = saved(session) or {}  # same address as before, so an open page reconnects
    key, used = old.get("key") or secrets.token_urlsafe(24), [time.time()]
    try:
        server = Server(("127.0.0.1", old.get("port", 0)), handler(office, key, used))
    except OSError:  # something else has that port now, so it may have been sent the old key
        key = secrets.token_urlsafe(24)
        server = Server(("127.0.0.1", 0), handler(office, key, used))
    info = {"port": server.server_address[1], "key": key, "opened": (opened(old) + [time.time()])[-20:]}
    file = STATE / f"{session}.json"
    file.touch(mode=0o600)
    file.write_text(json.dumps(info), encoding="utf-8")
    print(address(info), flush=True)

    code, updated, before = Path(__file__).read_bytes(), [], [b""]

    def close_when_unused():  # or when this program was updated: the page comes from the disk, so an old server would not know its new buttons
        while time.time() - used[0] < IDLE_EXIT and not updated:
            time.sleep(3)
            try:
                now = Path(__file__).read_bytes()
                if now != code and now == before[0] and b'\nif __name__ == "__main__":' in now:  # not while it is half written
                    trial = subprocess.run([sys.executable, os.path.abspath(__file__), "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                    if trial.returncode == 0:  # a version that cannot even start would leave no office at all
                        updated.append(True)
                before[0] = now
            except (OSError, subprocess.SubprocessError):
                pass
        server.shutdown()
    threading.Thread(target=close_when_unused, daemon=True).start()

    def watch_usage():  # only while someone has the page open
        while not updated:
            wait_for_next = 15
            if time.time() - used[0] < 60:
                try:
                    check_usage(USAGE_EVERY)
                except ValueError:
                    wait_for_next = 900
            time.sleep(wait_for_next)
    threading.Thread(target=watch_usage, daemon=True).start()
    threading.Thread(target=history, daemon=True).start()  # so the summary is kept even if nobody looks at the history
    threading.Thread(target=clear_files, daemon=True).start()
    server.serve_forever()
    if updated and not office.closed:  # the new version takes over the address, under this process, so whatever started it still holds it
        with office.lock:  # what is being saved right now gets saved, and nothing after it
            office.over = True
        server.server_close()
        lock.close()
        again = [sys.executable, os.path.abspath(__file__), "serve", "--session", session]
        if os.name != "nt":
            os.execv(sys.executable, again)
        if os.environ.get("AGENT_OFFICE_CHILD"):
            sys.exit(UPDATED)  # the first process starts the next one, so they do not pile up
        end = UPDATED
        while end == UPDATED:
            end = subprocess.call(again, env={**os.environ, "AGENT_OFFICE_CHILD": "1"})
        sys.exit(end)


def clear_files():
    """What was attached on the page is a copy, so it goes after a while."""
    for session in (STATE / "files").glob("*"):
        try:
            for folder in [] if is_link(session.parent) or is_link(session) or not session.is_dir() else list(session.iterdir()):
                file = attachment(folder)  # anything else was not put there by the office, so it stays
                if file and time.time() - folder.stat().st_mtime > KEEP_FILES:
                    file.unlink()
                    folder.rmdir()
        except OSError:
            pass


def listen(session):
    misses, told = 0, set()
    while misses < 10:
        info = saved(session)
        try:
            for r in call(info, "/api/take", {}):
                line = {k: r[k] for k in ("id", "action", "agent", "name", "role", "effort", "model") if k in r}
                text = r.get("text", "")
                line["text"] = text[:300]
                if len(text) > 300:
                    line["more"] = f"office.py request {r['id']}"
                if r.get("files"):
                    line["files"] = [f["path"] for f in r["files"]]
                if r["id"] not in told:
                    print("OFFICE REQUEST " + json.dumps(line), flush=True)  # JSON keeps it on one line, whatever was typed
                told.add(r["id"])
                call(info, "/api/seen", {"id": r["id"]})
            if told:
                return
            misses = 0
        except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
            misses += 1
        time.sleep(1)
    print("OFFICE CLOSED: the server is not running", flush=True)


def status(session):
    s = Office(session).state()
    print(f"{s['session']['title'] or s['session']['project']}: Claude: {s['lead']['activity']['text']}")
    for a in s["agents"]:
        if not a["fired"]:
            end = a["last"] if a["status"] in ("done", "stopped") else s["now"]
            print(f"- {a['name']} ({a['role']}; {a['model']} {a['effort']}): {a['status']}, {int((end - a['started']) / 60)} min, "
                  f"{a['steps']} steps. {a['activity']['text']}")
    waiting = [r["id"] for r in s["requests"] if r["status"] in ("queued", "seen")]
    print("Requests not finished: " + ", ".join(waiting) if waiting else "No open requests.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices="serve url listen status agent request done suggest usage window on off".split())
    ap.add_argument("args", nargs="*")
    ap.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    ap.add_argument("--failed", action="store_true")
    ap.add_argument("--chat", action="store_true")  # suggest: only counts when said in the chat itself
    a = ap.parse_intermixed_args()
    off = STATE / "off"
    if a.command in ("on", "off"):
        STATE.mkdir(parents=True, exist_ok=True)
        off.touch() if a.command == "off" else off.unlink() if off.exists() else None
        return print(f"The office opens by itself: {a.command}")
    if not re.fullmatch(r"[\w-]{8,64}", a.session):
        raise SystemExit("error: no session. Run this inside Claude Code, or pass --session ID")
    if a.command == "serve":
        return serve(a.session)
    if a.command == "listen":
        return listen(a.session)
    if a.command == "suggest":  # what the user may want to say next, shown in gray at Claude's desk
        text = " ".join(" ".join(a.args).split())
        if not text or len(text) > 160:
            raise SystemExit("error: one short sentence, at most 160 characters")
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = STATE / f"{a.session}.suggest.tmp"
        tmp.write_text(json.dumps({"text": text, "t": time.time(), "chat": a.chat}), encoding="utf-8")
        os.replace(tmp, STATE / f"{a.session}.suggest.json")
        return print("ok")
    if a.command == "window":  # how much context a model has, for the meter below the message box
        if len(a.args) != 2 or not a.args[0].startswith("claude-") or not a.args[1].isdigit() or not int(a.args[1]):
            raise SystemExit("usage: office.py window <model id> <tokens>")
        kept = read_json(STATE / "windows.json", {})
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "windows.json").write_text(json.dumps({**(kept if isinstance(kept, dict) else {}), a.args[0]: int(a.args[1])}), encoding="utf-8")
        return print("ok")
    if a.command == "usage":  # how full the plan's limits are, for the battery; the same for every office
        found = [re.fullmatch(r"\s*(.{1,60}?)\s*=\s*(\d{1,3}(?:\.\d+)?)%?\s*(?:@\s*(\S+))?\s*", x) for x in a.args]
        if not found or not all(found) or any(float(m[2]) > 100 or m[3] and not epoch(m[3]) for m in found):
            raise SystemExit('error: give each limit as "NAME=PERCENT USED@RESET TIME", such as "5-hour limit=51@2026-01-01T22:10:00Z"')
        keep_usage([{"name": m[1], "used": float(m[2]), "resets": epoch(m[3]) if m[3] else None} for m in found[:6]])
        return print("ok")
    if a.command == "status":
        return status(a.session)
    if a.command == "agent":
        d = Office(a.session).agent(a.args[0] if a.args else "")
        if not d:
            raise SystemExit("error: no such agent")
        text = "\n".join(["BRIEF", d["brief"], "DID", *(e["text"] for e in d["events"]), "REPORT", d["report"] or "none yet"])
        return print("\n".join("| " + line for line in text.splitlines()))  # marked, so nothing in it can pass for a request
    info = wait_for(a.session) if a.command == "url" else running(a.session)
    if not info:
        raise SystemExit("error: the office is not running. Start it with: office.py serve")
    if a.command == "url":
        return print(address(info) + ("\nauto-open: off" if off.exists() else ""))
    if not a.args:
        raise SystemExit("error: which request? For example: office.py done r1 \"told Juniper\"")
    if a.command == "request":
        r = next((r for r in read_json(STATE / f"{a.session}.requests.json", []) if r["id"] == a.args[0]), None)
        return print(json.dumps(r, indent=1) if r else "error: no such request")
    try:
        call(info, "/api/done", {"id": a.args[0], "note": sys.stdin.buffer.read().decode("utf-8", "replace") if a.args[1:] == ["-"] else " ".join(a.args[1:]), "failed": a.failed})
        print("ok")
    except Refused as e:
        raise SystemExit("error: " + json.loads(e.args[0])["error"])


if __name__ == "__main__":
    main()
