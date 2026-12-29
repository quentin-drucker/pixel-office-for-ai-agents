"""The Codex Wing: turns what a delegated run records into plain words, and serves the page that shows it.
Started with `delegate.py view`. Only listens on this computer, and every call needs the key in its address: that part is
the Agent Office's own code (../../agent-office). Standard library, Python 3.8+."""
import hmac, json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs

import delegate

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent-office" / "scripts"))
import office  # noqa: E402

PAGE = Path(__file__).resolve().parent.parent / "page" / "codex.html"
OFFICES = office.STATE  # where the Agent Offices of all chats keep their addresses
NAME = "codex-view"  # the office's helpers file an address under a session; this one page shows the runs of every chat
QUIET, SLOW, IDLE_EXIT, MAX_RAW = 120, 300, 3600, 400_000
RAW = {"brief": "brief.md", "patch": "changes.patch", "log": "codex.log"}
CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
SHELL = re.compile(r'^"?[^"\n]*?\b(?:powershell|pwsh|cmd|bash|zsh|sh)(?:\.exe)?"?\s+[-/]\w+\s+', re.I)
FILE = re.compile(r"(?<![$\w.@-])(?!_\.)[\w@-][\w.@-]*\.[A-Za-z]\w{0,7}\b")
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
RUNNERS = re.compile(r"python[\d.]*|py|node|npm|npx|pnpm|yarn|cargo|go|bash|sh|make|dotnet|deno|bun|uvx?")
STEP = re.compile(r"^\s*step \d{1,2} ?(?:/|of) ?\d{1,2}\s*[:.,-]?\s*", re.I)
TICK = re.compile(r"^\s*[-*] \[[ xX]\] .*$", re.M)


def clean(text):
    return CONTROL.sub("", str(text or "").replace("\r\n", "\n"))


def page():
    """The page, with the Agent Office's own cursors and drawing code put in, so that both always look alike."""
    art = office.PAGE.read_text(encoding="utf-8")
    cut = lambda a, b: art[art.index(a):art.index(b)]
    return PAGE.read_text(encoding="utf-8").replace("/*OFFICE ART*/", cut("const CURSORS = {", "let scrollEnd") + cut("const hash = (s, i)", "/* ---------- Furniture ---------- */")).encode()


def text_of(path, limit=None):
    try:
        with open(path, "rb") as f:
            return clean(f.read(limit).decode("utf-8", "replace"))
    except OSError:
        return ""


def command(raw):
    """What was really typed, without the shell around it."""
    s = SHELL.sub("", raw.strip(), count=1)
    return s[1:-1] if len(s) > 1 and s[0] == s[-1] and s[0] in "'\"" else s


def describe(raw):
    """A command as (kind, words a person understands). The most telling part of a longer command wins."""
    cmd, found = re.sub(r"""'"'|"'"|\\"|'\\''""", "'", command(raw[:8000])), {}
    cmd = cmd if cmd.startswith("@") else QUOTED.sub(lambda m: re.sub(r"[;|&\n]", "\0", m[0]), cmd)  # a sign inside quotes does not start a new command
    for part in [cmd] if cmd.startswith("@") else re.split(r"&&|\|\||[;|\n]", cmd):
        part = re.sub(r"^[\s({&]*(?:\$?\w+\s*=\s*)?", "", part)
        word = re.split(r"[\s(]", part, maxsplit=1)[0].strip("'\"").replace("\\", "/").split("/")[-1].lower()
        word = re.sub(r"\.exe$", "", word)
        files = list(dict.fromkeys(FILE.findall(part[len(word):].replace("\\", "/"))))
        runs = bool(RUNNERS.fullmatch(word))
        if word in ("pytest", "jest", "vitest", "ctest") or runs and re.search(r"\btests?\b|pytest|unittest|\btest_|[-_.]tests?\.", part, re.I):
            found.setdefault("test", "Running the tests")
        elif word.startswith("@") or runs:
            found.setdefault("run", f"Running {files[0]}" if files and not re.search(r"\s-[ce]?\s|\s-$", part + " ") and word[0] != "@" else "Trying something out with a small script")
        elif word == "git":
            found.setdefault("diff" if re.search(r"\b(diff|show)\b", part) else "list",
                             "Looking at what was changed" if re.search(r"\b(diff|show)\b", part) else "Checking the project's history and files")
        elif word in ("get-content", "gc", "cat", "type", "sed", "head", "tail", "nl", "less", "awk"):
            found["read"] = [*found.get("read", []), *files]
        elif word in ("rg", "grep", "select-string", "sls", "findstr", "ag"):
            m = re.search(r"(?:-pattern\s+|^\S+\s+(?:-[a-z]+\s+)*)(['\"])([\w .:()/-]{2,50})\1", part, re.I)
            found.setdefault("search", "Searching the code" + (f" for “{m[2]}”" if m else ""))
        elif word in ("get-childitem", "gci", "ls", "dir", "tree", "find", "test-path", "resolve-path"):
            found.setdefault("list", "Looking through the folders")
    for kind in ("test", "run", "diff", "read", "search", "list"):
        if kind == "read" and "read" in found:
            names = list(dict.fromkeys(found["read"]))
            return "read", "Reading " + (", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "") if names else "a file")
        if kind in found:
            return "read" if kind in ("diff", "list") else kind, found[kind]
    return "run", "Running a command"


def events(rd):
    """(time, event) for every complete line; a line still being written waits for the next look."""
    try:
        data = (rd / "events.jsonl").read_bytes()
    except OSError:
        return
    for line in data.split(b"\n")[:-1]:
        stamp, _, raw = line.partition(b"\t")
        try:
            e, t = json.loads(raw), float(stamp)
        except ValueError:
            continue
        if isinstance(e, dict):
            yield t, e


read = {}  # run -> (size of its record, steps, checklist): the page asks every second or two, and most of the time nothing is new


def steps_of(rd):
    """Everything Codex said and did, in order, and its checklist."""
    # ponytail: a record that grew is read again from the start; fine for the usual few hundred KB, not for many MB
    try:
        size = (rd / "events.jsonl").stat().st_size
    except OSError:
        return [], []
    known = read.get(rd)
    if not known or known[0] != size:
        while len(read) >= 8:
            read.pop(next(iter(read)), None)
        known = read[rd] = (size, *parse(rd))
    return known[1], [dict(x) for x in known[2]]


def parse(rd):
    steps, at, book = [], {}, office.Pictures(None)  # the office's checklist reader, fed by hand
    for t, e in events(rd):
        i = e.get("item") if isinstance(e.get("item"), dict) else {}
        kind, over = i.get("type"), e.get("type") == "item.completed"
        if kind in ("agent_message", "reasoning") and over:
            text = clean(i.get("text")).strip()
            if not text or i.get("phase") == "final_answer" or text.startswith('{"'):
                continue
            if kind == "agent_message":
                book.ticked(text, {})
                book.reached({"input": {"description": text}}, {})
                text = STEP.sub("", TICK.sub("", text).strip())
            steps.append({"kind": "say" if kind == "agent_message" else "think", "text": text or "Made a plan", "t": t, "end": t})
        elif kind == "command_execution":
            if i.get("id") not in at:
                at[i.get("id")] = len(steps)
                what, words = describe(clean(i.get("command")))
                steps.append({"kind": what, "text": words, "t": t, "code": command(clean(i.get("command")))[:20_000]})
            if over:
                steps[at[i.get("id")]].update(end=t, exit=i.get("exit_code"), out=clean(i.get("aggregated_output"))[:20_000])
        elif kind == "file_change" and over:
            names = [Path(str(c.get("path")).replace("\\", "/")).name for c in i.get("changes") or [] if isinstance(c, dict)]
            steps.append({"kind": "write", "text": "Editing " + (clean(", ".join(names[:4])) or "a file"), "t": t, "end": t})
        elif kind == "web_search" and over:
            steps.append({"kind": "web", "text": office.short(f"Looking up {clean(i.get('query')) or 'the web'}"), "t": t, "end": t})
        elif kind == "mcp_tool_call" and over:
            steps.append({"kind": "run", "text": office.short(f"Using {clean(i.get('tool')) or 'a tool'}"), "t": t, "end": t})
    return steps, (book.plan or {}).get("items") or []


def problem(rd):
    """What a failed run printed, for the terminal and the page."""
    lines = [str((e.get("error") or {}).get("message") if e.get("type") == "turn.failed" else e.get("message") or "")
             for _, e in events(rd) if e.get("type") in ("error", "turn.failed")]
    lines += [l for l in text_of(rd / "codex.log").splitlines() if re.match(r"(\S+Z )?ERROR\b", l, re.I) and not delegate.NOISE.search(l)]
    return office.short(clean(lines[-1]), 400) if lines else ""


def goal(brief, title):
    """The job in one or two sentences, from the brief Claude wrote."""
    m = re.search(r"^[ \t]*(?:objective|goal|task)[ \t]*:[ \t]*(\S.*)$", brief, re.I | re.M)
    said = (m[1] if m else title).strip()
    first = ""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", said):
        if first and len(first) + len(s) > 280:
            break
        first += (" " if first else "") + s
    return office.short(first, 400)


def chat_of(rd):
    """The chat that handed out this job; empty for jobs from before this was noted."""
    try:
        with open(rd / "chat", encoding="utf-8") as f:
            chat = f.read(100).strip()
    except (OSError, ValueError):
        return ""
    return chat if re.fullmatch(r"[\w-]{8,64}", chat) else ""


rooms, doors = {}, {}  # chat -> its transcript, and -> (when it was asked, the answer to come, the last answer)


def named(chat):
    """What the user calls that chat, and its project."""
    try:
        room = rooms.get(chat) or rooms.setdefault(chat, office.Office(chat))
        with room.lock:
            room.lead.update()
            return {"title": room.chat_name(), "project": Path(room.lead.cwd or "").name}
    except (SystemExit, OSError, ValueError):  # the transcript is gone
        return {"title": "", "project": ""}


def knock(chat):
    """The address of that chat's Agent Office if it answers right now."""
    info = office.saved(chat, OFFICES)
    try:
        if office.call(info, "/api/state?peek", timeout=3)["session"]["id"] == chat:
            return office.address(info)
    except (OSError, ValueError, KeyError, TypeError, office.http.client.HTTPException):
        pass


def door(chat):
    """Whether that chat's Agent Office is open. A closed one takes seconds to say so, so the answer counts at a later look.
    The address holds the office's key, so the page gets it only when the user goes there, after a new knock."""
    if not re.fullmatch(r"[\w-]{8,64}", chat):
        return False
    asked, coming, last = doors.get(chat, (0, None, None))
    if coming and coming.done():
        coming, last = None, bool(coming.result())
    if not coming and time.time() - asked > 10:
        asked, coming = time.time(), office.askers.submit(knock, chat)
    doors[chat] = (asked, coming, last)
    return bool(last)


def address(info):
    """With the chat it is opened from, so the page starts with that chat's jobs."""
    chat = os.environ.get("CLAUDE_CODE_SESSION_ID")
    return office.address(info) + (f"&chat={chat}" if chat else "")


def record(rd, name):
    """One of the adapter's own records; a damaged one counts as empty. A run goes by the name of its folder."""
    got = office.read_json(rd / name, None)
    if not isinstance(got, dict) or not got:
        return {}
    if name == "meta.json":
        got = {"title": "A job for Codex", "project": "", **got, "id": rd.name}
        for k in ("started", "timeout"):
            if not isinstance(got.get(k), (int, float)):
                got[k] = None
    return got


def state_of(rd, end):
    if end.get("status"):
        return {"ok": "done", "stopped": "stopped"}.get(end["status"], "failed")
    if delegate.is_live(rd):
        return "working"
    if delegate.settling(rd):
        return "finishing"
    end = record(rd, "end.json")  # it may have come in just now
    return state_of(rd, end) if end.get("status") else "cut"


def answer(rd):
    r = office.read_json(rd / "result.json", None)
    return r if isinstance(r, dict) else None


def found(a):
    f = (a or {}).get("findings")
    return [x for x in f if isinstance(x, dict)] if isinstance(f, list) else []


def runs():
    """Every known run, newest first: the log keeps old ones, the folders hold what is still running."""
    rows, verdicts = delegate.read_log()
    out = {}
    for f in rows:
        f = f + [""] * (10 - len(f))
        out[f[0]] = {"id": f[0], "mode": f[2], "project": f[3], "status": f[4], "secs": int(f[5]) if f[5].isdigit() else 0, "title": f[6], "model": f[7],
                     "effort": f[8], "tokens": int(f[9].split()[0]) if f[9][:1].isdigit() else None, "state": {"ok": "done", "stopped": "stopped"}.get(f[4], "failed")}
    for rd in (delegate.STATE / "runs").glob("*"):
        meta = record(rd, "meta.json")
        if rd.name in out:
            a = answer(rd)
            out[rd.name].update(open=True, found=len(found(a)) if a else None, chat=chat_of(rd))
        elif meta:
            out[rd.name] = {**meta, "open": True, "chat": chat_of(rd), "state": state_of(rd, record(rd, "end.json"))}
    for i, r in out.items():
        try:
            r["started"] = r.get("started") or time.mktime(time.strptime(i[:15], "%Y%m%d-%H%M%S"))
        except ValueError:
            r["started"] = 0
        verdict, _, note = verdicts.get(i, "").partition(" ")
        r.update(verdict=verdict, note=note)
    return sorted(out.values(), key=lambda r: r["id"], reverse=True)


def detail(rid):
    """One run in full, without the long outputs: the page asks for those when a step is opened."""
    rd = delegate.run_dir(rid)
    if not rd:
        return None
    meta, end = record(rd, "meta.json"), record(rd, "end.json")
    steps, plan = steps_of(rd)
    if meta:
        state = state_of(rd, end)
    else:  # from before the view: the log knows how it ended
        state = next((r["state"] for r in runs() if r["id"] == rid and r.get("status")), "done" if answer(rd) else "cut")
    if state == "done":
        for x in plan:
            x["status"] = "completed" if x["status"] == "in_progress" else x["status"]
    now, brief = time.time(), text_of(rd / "brief.md").split("--- BRIEF ---\n")[-1]
    last = max([meta.get("started") or 0, *(s.get("end") or s["t"] for s in steps)])
    busy = [s for s in steps if "end" not in s] if state == "working" else []
    a = answer(rd) or {}
    return {"id": rid, "state": state, "goal": goal(brief, meta.get("title") or "A job for Codex"), "now": now, "started": meta.get("started"), "last": last,
            "quiet": state == "working" and now - last > (SLOW if busy else QUIET), "busy": busy[-1]["text"] if busy else "", "deadline": (meta.get("started") or 0) + (meta.get("timeout") or 0),
            "timeout": meta.get("timeout"), "stopping": (rd / "stop").exists(), "recorded": bool(meta), "images": meta.get("images") or 0, "plan": plan,
            "steps": [{**{k: v for k, v in s.items() if k not in ("out", "code")}, "more": "code" in s} for s in steps],
            "summary": clean(a.get("summary")), "findings": found(a), "tests": a.get("tests_run") or [], "questions": a.get("open_questions") or [], "files": a.get("files_changed") or [],
            "problem": problem(rd) if state in ("failed", "cut") else "", "status": end.get("status"), "intact": end.get("readonly_intact"), "warning": end.get("warning"),
            "raw": [k for k, f in RAW.items() if (rd / f).is_file() and (rd / f).stat().st_size]}


def step(rid, n):
    rd = delegate.run_dir(rid)
    steps = steps_of(rd)[0] if rd else []
    return {"code": steps[n].get("code", ""), "out": steps[n].get("out", ""), "exit": steps[n].get("exit"), "running": "end" not in steps[n]} if 0 <= n < len(steps) else None


def stop(rid):
    rd = delegate.run_dir(rid)
    if not rd or not delegate.is_live(rd):
        raise ValueError("That run is no longer going.")
    (rd / "stop").touch()  # the adapter that started Codex looks for this every second and ends it
    return {"ok": True}


def handler(key, used):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"), ("Content-Security-Policy", office.CSP)):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):  # the same checks as the Agent Office: the right address, then the key
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.reply(403, {"error": "Wrong address."})
            elif self.command == "GET" and re.fullmatch(r"/api/hello\?[0-9a-f]{32}", self.path):
                self.reply(200, {"proof": office.proof(key, port, self.path[-32:])})
            elif self.path != "/" and not hmac.compare_digest((self.headers.get("X-Office-Key") or "").encode(), key.encode()):
                self.reply(403, {"error": "Missing or wrong key."})
            else:
                used[0] = time.time()
                return True

        def do_GET(self):
            if not self.allowed():
                return
            path, _, query = self.path.partition("?")
            asked = {k: v[0] for k, v in parse_qs(query).items()}
            if path == "/":
                return self.reply(200, page(), "text/html")
            if path == "/api/state":
                jobs = runs()
                chats = {c: named(c) for c in {r.get("chat") for r in jobs} | {asked.get("chat")} if c and re.fullmatch(r"[\w-]{8,64}", c)}
                return self.reply(200, {"session": {"id": NAME}, "now": time.time(), "auto": not delegate.AUTO_OFF.exists(), "runs": jobs, "chats": chats, "office": asked["chat"] if door(asked.get("chat", "")) else None})
            if path == "/api/office":
                there = knock(asked["chat"]) if re.fullmatch(r"[\w-]{8,64}", asked.get("chat", "")) else None
                return self.reply(200, {"url": there}) if there else self.reply(404, {"error": "That Agent Office is closed. Ask Claude to open it."})
            got = None
            if path == "/api/run":
                got = detail(asked.get("id", ""))
            elif path == "/api/step":
                got = step(asked.get("id", ""), int(asked["n"]) if re.fullmatch("[0-9]{1,8}", asked.get("n", "")) else -1)
            elif path == "/api/raw" and asked.get("what") in RAW and delegate.run_dir(asked.get("id", "")):
                got = {"text": text_of(delegate.run_dir(asked["id"]) / RAW[asked["what"]], MAX_RAW)}
            self.reply(200, got) if got else self.reply(404, {"error": "Not found."})

        def do_POST(self):
            if not self.allowed():
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if 0 < size <= 4096 else None
                if self.path != "/api/stop" or not isinstance(body, dict):
                    return self.reply(404, {"error": "Not found."})
                self.reply(200, stop(str(body.get("id"))))
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            except OSError:
                self.reply(500, {"error": "Could not stop it. Try again."})
    return Handler


def serve():
    office.STATE = delegate.STATE  # its lock and address helpers then keep this page's files beside the runs
    office.STATE.mkdir(parents=True, exist_ok=True)
    lock = office.only_one(NAME)
    if not lock:
        return print(address(office.wait_for(NAME)))
    old = office.saved(NAME) or {}  # same address as before, so an open page reconnects
    key, used = old.get("key") or office.secrets.token_urlsafe(24), [time.time()]
    try:
        server = office.Server(("127.0.0.1", old.get("port", 0)), handler(key, used))
    except OSError:  # something else has that port now, so it may have been sent the old key
        key = office.secrets.token_urlsafe(24)
        server = office.Server(("127.0.0.1", 0), handler(key, used))
    info, file = {"port": server.server_address[1], "key": key}, office.STATE / f"{NAME}.json"
    file.touch(mode=0o600)
    file.write_text(json.dumps(info), encoding="utf-8")
    print(address(info), flush=True)

    def close_when_unused():
        while time.time() - used[0] < IDLE_EXIT:
            time.sleep(5)
        server.shutdown()
    threading.Thread(target=close_when_unused, daemon=True).start()
    server.serve_forever()


def url():
    office.STATE = delegate.STATE
    print(address(office.wait_for(NAME)))


def watch(rd):
    """The same steps in a terminal, for when no page can be opened."""
    shown = 0
    while True:
        running = delegate.is_live(rd) or delegate.settling(rd)  # checked before reading, so the last lines are never missed
        steps = steps_of(rd)[0]
        for s in steps[shown:]:
            if running and "end" not in s:
                break
            shown += 1
            bad = f" (ended with code {s['exit']})" if s.get("exit") else ""
            print(clean(f"\n{s['text']}" if s["kind"] in ("say", "think") else f"  - {s['text']}{bad}"))
        sys.stdout.flush()
        if not running:
            break
        time.sleep(0.3)
    a = answer(rd) or {}
    print(f"\n{clean(a.get('summary')) or problem(rd) or 'No answer was recorded.'}")
    for f in found(a):
        print(f"  - {clean(f.get('severity'))}: {clean(f.get('title'))}")
    print("\nRun ended. Claude now checks the result.")
