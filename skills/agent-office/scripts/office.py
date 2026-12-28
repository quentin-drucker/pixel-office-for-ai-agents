#!/usr/bin/env python3
"""Agent Office: a local page that shows this session's subagents and passes the user's requests to Claude.

  serve           run the office (keep it in the background); prints its address. Closes after an hour unused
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
import argparse, base64, binascii, collections, hashlib, hmac, http.client, json, os, random, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
STATE = CLAUDE / "state" / "agent-office"
PAGE = Path(__file__).resolve().parent.parent / "page" / "index.html"
QUIET, IDLE_EXIT, MAX_TEXT = 120, 3600, 4000
ACTIONS, MODELS, EFFORTS = {"message", "stop", "fire", "reassign", "hire", "ask"}, {"opus", "sonnet", "haiku", "fable"}, {"medium", "high", "xhigh", "max"}
NAMES = """Juniper Biscuit Pixel Mango Olive Rocket Waffles Clover Ziggy Pepper Marble Noodle Hazel Turbo Poppy Gizmo
Maple Dumpling Comet Basil Sprout Bingo Willow Pickle Cosmo Ginger Domino Peaches Orbit Figgy Tango Mochi Banjo
Saffron Doodle Echo Truffle Pogo Nimbus Kiwi""".split()
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data: blob:; "
       "base-uri 'none'; form-action 'none'")


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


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
        return "run", short(i.get("description") or "Running a command" + tool)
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
    content = (e.get("message") or {}).get("content") if e.get("type") == "user" else None
    for b in content if isinstance(content, list) else []:
        if b.get("type") == "image":
            yield "", b.get("source") or {}
        elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            for x in b["content"]:
                if x.get("type") == "image":
                    yield b.get("tool_use_id") or "", x.get("source") or {}


class Pictures:
    """The pictures an agent looked at, or the user sent. The transcript keeps each one as it was at that moment, so no other file is ever read."""
    KINDS = ("image/png", "image/jpeg", "image/gif", "image/webp")

    def __init__(self, path):
        self.path, self.pos, self.list, self.names = path, 0, [], {}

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
                    if b'"tool_use"' in line or b'"type":"image"' in line or b'"type": "image"' in line:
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
        for n, (call, source) in enumerate(images(e)):
            if source.get("type") == "base64" and source.get("media_type") in self.KINDS:
                self.list.append({"key": f"{at}-{n}", "t": epoch(e.get("timestamp")) or 0, "call": call, "name": self.names.get(call, "Picture") if call else "Sent by you"})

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


ODD = (ValueError, AttributeError, TypeError, KeyError, RecursionError)  # what a record of an unknown shape can cause


class Transcript:
    """Follows one transcript, reading only what was added since the last look."""

    def __init__(self, path, tail=None):
        self.path, self.pos, self.events, self.steps = path, 0, [], 0
        self.work = 0  # grows with every sign of life; a stopped agent whose count grew was woken up
        self.brief = self.report = self.cwd = self.started = self.last = None
        self.got, self.replies, self.idle = [], [], 0  # messages after the brief, reports handed in, seconds asleep in between
        self.chat = []  # what the user typed in the chat and Claude's closing answers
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
        except OSError:
            pass
        return self

    def add(self, e):
        if e.get("type") == "custom-title":
            self.title = str(e.get("customTitle") or "") or self.title
            return
        t = epoch(e.get("timestamp")) or self.last or time.time()
        mine = typed(e)
        if mine:
            self.chat.append({"t": t, "who": "me", "text": mine})
        asleep, before = self.end, self.report
        self.cwd = e["cwd"] if isinstance(e.get("cwd"), str) else self.cwd
        content = (e.get("message") or {}).get("content")
        if e.get("type") == "user" and content:
            texts = [content] if isinstance(content, str) else [b.get("text", "") for b in content if b.get("type") == "text"]
            texts = [x for x in texts if x.strip() and not x.lstrip().startswith("<system-reminder")]
            if self.brief:
                self.got.extend({"t": t, "text": x} for x in texts)
            self.brief = self.brief or (texts[0] if texts else None)
            if texts:
                self.end = "stopped" if texts[-1].startswith("[Request interrupted") else None
                self.work += self.end is None
        elif e.get("type") == "assistant" and isinstance(content, list):
            self.work += 1
            handed_in, self.end = self.end == "done" and bool(self.report), None
            said = "\n\n".join(b["text"] for b in content if b.get("type") == "text" and b.get("text", "").strip())
            if e["message"].get("stop_reason") == "end_turn":
                if said:
                    self.chat.append({"t": t, "who": "them", "text": said})
                self.report, self.end = self.report if handed_in else said or self.report, "done"
            for b in content:
                if b.get("type") == "tool_use":
                    given = b.get("input") if isinstance(b.get("input"), dict) else {}
                    kind, text = describe(b.get("name", ""), given)
                    more = {"call": b.get("id") or "", **changed(b.get("name", ""), given)}
                    self.steps, self.end = self.steps + 1, "done" if kind == "report" else None
                    if kind == "report":
                        self.report = str(given.get("message", ""))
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

    def activity(self):
        e = self.events[-1] if self.events else {"kind": "think", "text": "Getting started"}
        return {"kind": "think" if e["kind"] == "say" else e["kind"], "text": short(e["text"])}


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
        self.heard = 0.0
        self.skipped, self.before = self.lead.pos, None
        self.named, self.title = None, ""
        self.albums = {}

    def save(self, requests):
        """On disk first, so a failed write changes nothing."""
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
                        "model": meta.get("model") or "", "effort": meta.get("effort") or "", "status": status,
                        "fired": halted and ended[-1]["action"] in ("fire", "reassign") or leaving and status in ("done", "stopped"),
                        "started": t.started, "last": t.last, "steps": t.steps, "activity": t.activity()})
        return out

    def answers(self, aid, t):
        """The agent's reports, each marked if it answers a message from the page."""
        sent = [r["text"].strip() for r in self.requests if r["agent"] == aid and r["action"] == "message"]
        return [{"t": x["t"], "text": x["text"], "answer": any(s in got for s in sent for got in x["to"])} for x in t.replies]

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
                    "listening": time.time() - self.heard < 5, "now": time.time(), "page": int(PAGE.stat().st_mtime),
                    "lead": {"activity": self.lead.activity(), "last": self.lead.last, "resting": self.lead.end is not None},
                    "agents": self.people(), "requests": [r for n, r in enumerate(self.requests, 1)
                                                          if r["status"] in ("queued", "seen") or n > len(self.requests) - 40]}

    def agent(self, aid):
        with self.lock:
            if aid == "lead":
                t = self.lead.update()
                return {"id": aid, "brief": "", "report": t.report, "replies": [], "chat": self.talked(), "events": t.events}
            t = dict(self.look()).get(aid)
            if not t:
                return None
            replies = self.answers(aid, t)
            return {"id": aid, "brief": t.brief or "", "events": t.events, "replies": [r for r in replies if r["answer"]][-20:],
                    "report": next((r["text"] for r in reversed(replies) if not r["answer"]), t.report)}

    def pictures(self):
        """Every picture of this chat, oldest first."""
        with self.lock:
            for aid, path in [("lead", self.main), *((i, t.path) for i, t in self.look())]:
                self.albums.setdefault(aid, Pictures(path)).update()
            return sorted(({"agent": aid, **p} for aid, album in self.albums.items() for p in album.list), key=lambda p: p["t"])

    def picture(self, aid, key):
        with self.lock:
            if aid not in self.albums:  # an earlier chat that was put away in the meantime
                self.pictures()
            return self.albums[aid].one(key) if aid in self.albums else None

    def talked(self):
        """The conversation in the chat. One screenshot can fill the part of the file that the lead's transcript starts with,
        so what came before is searched once, reading only the lines that can hold a message."""
        if self.before is None:
            old, at = Transcript(self.main), 0
            try:
                with open(self.main, "rb") as f:
                    for line in f:
                        if at >= self.skipped:
                            break
                        at += len(line)
                        if b'"end_turn"' in line or b'"human"' in line:
                            try:
                                old.add(json.loads(line))
                            except ODD:
                                continue
                            old.chat, old.events, old.got, old.replies = old.chat[-24:], [], [], []
            except OSError:
                pass
            self.before = old.chat
        return (self.before + self.lead.chat)[-24:]

    def ask(self, body):
        with self.lock:
            if not isinstance(body.get("action"), str) or body["action"] not in ACTIONS:
                raise ValueError("Unknown action.")
            fixed = {"ask": {"id": "lead", "name": "Claude"}, "hire": {"id": "hire", "name": "New hire"}}
            person = fixed.get(body["action"]) or next((a for a in self.people() if a["id"] == body.get("agent")), None)
            if not person:
                raise ValueError("That agent is not in this office.")
            r = {"id": f"r{len(self.requests) + 1}", "agent": person["id"], "name": person["name"], "action": body["action"],
                 "status": "queued", "note": "", "at": time.time()}
            for key, allowed in (("text", None), ("role", None), ("effort", EFFORTS), ("model", MODELS)):
                value = body.get(key)
                if value in (None, ""):
                    continue
                if not isinstance(value, str) or len(value) > MAX_TEXT or (allowed and value not in allowed):
                    raise ValueError(f"That {key} is not valid (text can be up to {MAX_TEXT} characters).")
                r[key] = value
            if r["action"] in ("message", "ask", "hire") and not r.get("text", "").strip():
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
                used[0] = time.time()
                return True

        def do_GET(self):
            if not self.allowed():
                return
            path, _, query = self.path.partition("?")
            if path == "/":
                return self.reply(200, PAGE.read_bytes(), "text/html")
            if path not in ("/api/state", "/api/agent", "/api/offices", "/api/history", "/api/pictures", "/api/picture"):
                return self.reply(404, {"error": "Not found."})
            asked = {k: v[0] for k, v in parse_qs(query).items()}
            try:
                room = look_back(asked["past"]) if "past" in asked else office
            except (OSError, ValueError):
                return self.reply(404, {"error": "That office is no longer stored."})
            if path == "/api/state":
                return self.reply(200, room.state())
            if path == "/api/history":
                return self.reply(200, {"history": history()})
            if path == "/api/offices":
                return self.reply(200, {"offices": all_offices(office, {"port": self.server.server_address[1], "key": key}), "page": int(PAGE.stat().st_mtime)})
            if path == "/api/pictures":
                return self.reply(200, {"pictures": room.pictures()})
            if path == "/api/picture":
                found = room.picture(asked.get("agent", ""), asked.get("key", ""))
                return self.reply(200, found[1], found[0]) if found else self.reply(404, {"error": "No such picture."})
            if path == "/api/agent":
                found = room.agent(asked.get("id", ""))
                return self.reply(200 if found else 404, found or {"error": "No such agent."})

        def do_POST(self):
            if not self.allowed():
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 <= size <= 65536:
                    raise ValueError("Too long.")
                body = json.loads(self.rfile.read(size) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("Not a request.")
                act = {"/api/request": office.ask, "/api/take": lambda b: office.take(),
                       "/api/seen": office.seen, "/api/done": office.close, "/api/open": lambda b: open_chat(b.get("past") or office.session)}.get(self.path)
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


def saved(session):
    info = read_json(STATE / f"{session}.json", None)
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
        s = call(info, "/api/state", timeout=3)
        if s["session"]["id"] == session:
            return summary(s, info)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        pass
    gone[session] = (wrote, time.time() + 15)


def summary(s, info):
    return {"id": s["session"]["id"], "title": s["session"]["title"], "project": s["session"]["project"], "url": address(info),
            "now": s["now"], "lead": s["lead"], "agents": [{k: a[k] for k in ("id", "name", "seed", "status", "activity")} for a in s["agents"] if not a["fired"]]}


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
    wait(looks.values(), timeout=1.5)
    for i, look in looks.items():
        if look.done():
            latest[i] = look.result()
    found = [latest[i] for i in others if latest.get(i)]
    return sorted([{**summary(office.state(), info), "here": True}, *found], key=lambda o: (o["title"].lower(), o["id"]))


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

    def close_when_unused():
        while time.time() - used[0] < IDLE_EXIT:
            time.sleep(5)
        server.shutdown()
    threading.Thread(target=close_when_unused, daemon=True).start()
    threading.Thread(target=history, daemon=True).start()  # so the summary is kept even if nobody looks at the history
    server.serve_forever()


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
    ap.add_argument("command", choices="serve url listen status agent request done on off".split())
    ap.add_argument("args", nargs="*")
    ap.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    ap.add_argument("--failed", action="store_true")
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
