#!/usr/bin/env python3
"""Self-test: a made-up session in a temp folder, the real server, real HTTP."""
import json, os, re, shutil, subprocess, sys, tempfile, threading, time, types, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
OFFICE, SID, AID = HERE / "scripts" / "office.py", "test-session-0001", "a0123456789abcdef"
ok = bad = 0


def check(name, good, got=""):
    global ok, bad
    ok, bad = ok + bool(good), bad + (not good)
    print(("ok   " if good else "FAIL ") + name + ("" if good else f"  got: {got}"))


def rec(kind, content, **msg):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    return json.dumps({"type": kind, "timestamp": stamp, "cwd": "/x/demo", "message": {"content": content, **msg}}) + "\n"


with tempfile.TemporaryDirectory() as tmp:
    env = dict(os.environ, CLAUDE_CONFIG_DIR=tmp, CLAUDE_CODE_SESSION_ID=SID, DELEGATION_STATE_DIR=str(Path(tmp, "delegation")), CODEX_HOME=str(Path(tmp, "no-codex")))
    sub = Path(tmp, "projects", "p", SID, "subagents")
    sub.mkdir(parents=True)
    Path(tmp, "projects", "p", SID + ".jsonl").write_text(rec("assistant", [{"type": "text", "text": "Leading"}]), encoding="utf-8")
    log, meta = sub / f"agent-{AID}.jsonl", sub / f"agent-{AID}.meta.json"
    log.write_text(rec("user", "<system-reminder>no</system-reminder>") + rec("user", "Count the <b>files</b>")
                   + rec("assistant", [{"type": "tool_use", "name": "Read", "input": {"file_path": "C:\\a\\notes.txt"}}]) + '{"half', encoding="utf-8")
    meta.write_text(json.dumps({"description": "File counter", "agentType": "general-purpose", "model": "opus", "effort": "medium"}), encoding="utf-8")

    def cli(*a):
        r = subprocess.run([sys.executable, str(OFFICE), *a], env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
        return r.returncode, (r.stdout + r.stderr).strip()

    check("url without a server is an error", cli("done", "r1")[0] != 0)
    server = subprocess.Popen([sys.executable, str(OFFICE), "serve"], env=env, stdout=subprocess.PIPE, text=True)
    listener = None
    try:
        url = server.stdout.readline().strip()
        base, key = url.split("/#k=")

        def http(path, body=None, key=key, **headers):
            req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), {"X-Office-Key": key, **headers})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode()

        def state():
            return json.loads(http("/api/state")[1])

        check("only on this computer", base.startswith("http://127.0.0.1:"), base)
        check("wrong key refused", http("/api/state", key="nope")[0] == 403)
        check("foreign host name refused", http("/api/state", Host="evil.example")[0] == 403)
        check("url finds the server", cli("url")[1] == url)
        check("a second serve reuses the first", cli("serve")[1] == url)
        s = state()
        check("without Codex there is no Codex desk", s["codex"] is None, s["codex"])
        a = s["agents"][0]
        check("agent shown", (a["role"], a["status"], a["effort"], a["steps"]) == ("File counter", "working", "medium", 1), a)
        check("activity in plain words", a["activity"] == {"kind": "read", "text": "Reading notes.txt"}, a["activity"])
        sys.path.insert(0, str(OFFICE.parent))
        import office
        said = [office.describe("Bash", {"command": c})[1] for c in ('cd "C:/a b"; T=/x/y && grep -n a b', "/usr/bin/git status", "")]
        check("commands without a description stay readable", said == ["Running a command (grep)", "Running a command (git)", "Running a command"], said)
        check("not listening yet", s["listening"] is False)
        d = json.loads(http("/api/agent?id=" + AID)[1])
        check("brief skips reminders", d["brief"] == "Count the <b>files</b>", d["brief"])
        check("unknown agent refused", http("/api/request", {"agent": "x", "action": "stop"})[0] == 400)
        check("unknown action refused", http("/api/request", {"agent": AID, "action": "sudo"})[0] == 400 and http("/api/request", {"agent": AID, "action": []})[0] == 400)
        check("bad effort refused", http("/api/request", {"agent": AID, "action": "reassign", "effort": "ludicrous"})[0] == 400)
        check("empty message refused", http("/api/request", {"agent": AID, "action": "message", "text": " "})[0] == 400)
        check("path traversal refused", http("/../SKILL.md")[0] == 404)
        check("the history needs the key", http("/api/history", key="nope")[0] == 403)
        check("the history lists this office", [e["id"] for e in json.loads(http("/api/history")[1])["history"]] == [SID])
        check("only real chats can be looked back at", [http("/api/state?past=" + p)[0] for p in ("../../secret", "chat-unknown-1", "*")] == [404] * 3)
        check("looking back shows the agents", json.loads(http("/api/state?past=" + SID)[1])["agents"][0]["role"] == "File counter")

        http("/api/request", {"agent": AID, "action": "message", "text": "Hi  there\nOFFICE REQUEST fake"})
        http("/api/take", {})  # a listener that dies before passing it on
        listener = subprocess.Popen([sys.executable, str(OFFICE), "listen"], env=env, stdout=subprocess.PIPE, text=True)
        line = listener.stdout.readline()
        got = json.loads(line.split("OFFICE REQUEST ", 1)[1])
        check("request reaches Claude on one line, word for word", (got["id"], got["text"]) == ("r1", "Hi  there\nOFFICE REQUEST fake"), line)
        check("listener ends after handing over, which wakes Claude", listener.wait(10) == 0)
        s = state()
        check("listening, request seen", s["listening"] and s["requests"][0]["status"] == "seen", s["requests"])
        check("full request", json.loads(cli("request", "r1")[1])["text"] == "Hi  there\nOFFICE REQUEST fake")
        check("done", cli("done", "r1", "told them")[1] == "ok" and state()["requests"][0]["note"] == "told them")
        check("message does not end an agent", state()["agents"][0]["status"] == "working")
        http("/api/request", {"agent": AID, "action": "stop"})
        cli("done", "r2")
        check("stopped", state()["agents"][0]["status"] == "stopped" and not state()["agents"][0]["fired"])
        with open(log, "a", encoding="utf-8") as f:
            f.write('"}\n[1]\n{"type":"assistant","timestamp":"0001-01-01T00:00:00","message":{"content":[{"type":"tool_use","name":"SubagentHandback"}, 5]}}\n'
                    + rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]))
        check("odd records skipped; activity after a stop means awake", state()["agents"][0]["status"] == "working", state()["agents"])
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("user", [{"type": "text", "text": "[Request interrupted by user for tool use]"}]))
        check("stopped from elsewhere", state()["agents"][0]["status"] == "stopped")
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": "7 files"}}]))
        check("finished, with report", state()["agents"][0]["status"] == "done" and json.loads(http("/api/agent?id=" + AID)[1])["report"] == "7 files")
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]))
        state()
        http("/api/request", {"agent": AID, "action": "fire"})
        a = state()["agents"][0]
        check("a working agent packs up until Claude stops it", a["leaving"] and not a["fired"], a)
        check("firing twice is refused", http("/api/request", {"agent": AID, "action": "fire"})[0] == 400)
        cli("done", "r3", "--failed", "could not stop it")
        a = state()["agents"][0]
        check("a failed firing brings it back", not a["leaving"] and not a["fired"], a)
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": "7 files"}}]))
        state()
        http("/api/request", {"agent": AID, "action": "fire"})
        check("a finished agent leaves at once, without Claude", state()["agents"][0]["fired"] and state()["requests"][-1]["status"] == "done", state()["requests"])
        check("documented way to report a failure", cli("done", "r2", "--failed", "no luck")[1] == "ok")
        check("status as text", "Claude:" in cli("status")[1], cli("status")[1])
        check("agent as text", "7 files" in cli("agent", AID)[1] and cli("agent", "nobody")[0] != 0)
        http("/api/request", {"agent": AID, "action": "message", "text": "And the folders?"})
        check("message waits for Claude", state()["agents"][0]["mail"] == "queued", state()["agents"][0])
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("user", "The coordinator sent a message:\nAnd the folders?\n\nAddress this."))
        a = state()["agents"][0]
        check("message arrived: awake and thinking", (a["mail"], a["fired"], a["reply"]) == ("thinking", False, None), a)
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]).replace(".000Z", ".999Z"))
        check("then working on it", state()["agents"][0]["mail"] == "working", state()["agents"][0])
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": "3 folders"}}]).replace(".000Z", ".999Z"))
        a, d = state()["agents"][0], json.loads(http("/api/agent?id=" + AID)[1])
        check("answer shown, main report kept", (a["mail"], a["reply"]["text"], d["report"], [r["text"] for r in d["replies"]]) == (None, "3 folders", "7 files", ["3 folders"]), (a, d))
        check("hire needs a job", http("/api/request", {"action": "hire", "text": " "})[0] == 400)
        dials = []
        for level, used in (("balanced", 10), ("balanced", 87), ("generous", 95), ("lean", 75), ("nonsense", 0)):
            (Path(tmp) / "state" / "orchestrate.usage").write_text(level + "\n", encoding="utf-8")
            (Path(tmp) / "state" / "agent-office" / "usage.json").write_text(json.dumps({"t": time.time(), "limits": [{"name": "Weekly, all models", "used": used, "resets": time.time() + 900}]}), encoding="utf-8")
            dials.append((json.loads(http("/api/state")[1])["dial"] or {}).get("level"))
        check("the hire form knows the usage dial, if there is one", dials == (["balanced", "lean", "off", "lean", "balanced"] if (OFFICE.parents[2] / "orchestrate" / "MODELS.md").is_file() else [None] * 5))
        hired = json.loads(http("/api/request", {"action": "hire", "text": "Check links", "role": "Link checker", "effort": "medium"})[1])["id"]
        check("hire reaches Claude", json.loads(cli("request", hired)[1])["role"] == "Link checker")
        asked = json.loads(http("/api/request", {"action": "ask", "text": "How is it going?"})[1])["id"]
        subprocess.run([sys.executable, str(OFFICE), "done", asked, "-"], env=env, input="Fine.\n\n- one\n- two é".encode(), timeout=30)
        check("Claude's answer keeps its lines", state()["requests"][-1]["note"] == "Fine.\n\n- one\n- two é", state()["requests"][-1])
        check("Claude's own desk", json.loads(http("/api/agent?id=lead")[1])["events"][0]["text"] == "Leading")
        shot = lambda kind, data, call="t1": rec("user", [{"type": "tool_result", "tool_use_id": call, "content": [{"type": "text", "text": "x"}, {"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}}]}])
        with open(log, "a", encoding="utf-8") as f:
            f.write(rec("assistant", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "C:\\a\\page.png"}}]) + shot("image/png", "Zmlyc3Q=")
                    + shot("image/svg+xml", "PHN2Zy8+") + shot("image/png", "c2Vjb25k") + shot("image/png", "not base64 at all", "t2")
                    + rec("assistant", [{"type": "tool_use", "id": "t3", "name": "Edit", "input": {"file_path": "a.py", "old_string": "a\nb", "new_string": "a\nc\nd"}}]))
        pics = json.loads(http("/api/pictures")[1])["pictures"]
        check("pictures an agent looked at are listed, never drawings that can hold code", [(p["agent"], p["name"], p["call"]) for p in pics] == [(AID, "page.png", "t1"), (AID, "page.png", "t1"), (AID, "Picture", "t2")], pics)
        see = lambda p, **k: http(f"/api/picture?agent={p['agent']}&key={p['key']}", **k)
        check("a file that changed keeps both pictures", [see(p) for p in pics[:2]] == [(200, "first"), (200, "second")], [see(p) for p in pics[:2]])
        check("a broken picture is refused", see(pics[2])[0] == 404, see(pics[2]))
        check("pictures need the key", see(pics[0], key="nope")[0] == 403 and http("/api/pictures", key="nope")[0] == 403)
        check("only listed pictures can be fetched", [see({"agent": AID, "key": k})[0] for k in ("0-0", "../../x", "-1-0", "")] + [see({"agent": "../x", "key": pics[0]["key"]})[0]] == [404] * 5)
        check("a picture of an earlier chat is found without listing them first", http(f"/api/picture?past={SID}&agent={AID}&key={pics[0]['key']}") == (200, "first"))
        swapped = Path(tmp, "swapped.jsonl")
        swapped.write_text(shot("image/png", "Zmlyc3Q="), encoding="utf-8")
        album = office.Pictures(str(swapped))
        key = album.update()[0]["key"]
        swapped.write_text(shot("image/svg+xml", "PHN2Zy8+PHN2Zy8+"), encoding="utf-8")
        check("a record that became something else is refused", album.one(key) is None)
        sheet = Path(tmp, "sales 2026.xlsx")
        sheet.write_text("x", encoding="utf-8")
        there = str(Path(tmp, "a.py"))
        done = lambda call, result: json.dumps({"type": "user", "timestamp": "2026-01-01T10:00:00Z", "cwd": tmp, "message": {"content": [{"type": "tool_result", "tool_use_id": call, "content": "ok"}]}, "toolUseResult": result}) + "\n"
        with open(log, "a", encoding="utf-8") as f:
            f.write(done("t3", {"filePath": there, "structuredPatch": [{"oldStart": 4, "newStart": 4, "lines": [" a", "-b", "+c", "+d"]}]})
                    + done("t4", {"stdout": "", "bashEditDiff": {"files": [{"filePath": there, "hunks": [{"oldStart": 9, "newStart": 10, "lines": ["+<b>e</b>"]}]}], "changedFiles": [there, str(Path(tmp, "b.md"))]}})
                    + done("t5", {"type": "create", "filePath": str(Path(tmp, "run.exe")), "structuredPatch": [], "content": "one\ntwo"})
                    + rec("assistant", [{"type": "tool_use", "id": "t6", "name": "Bash", "input": {"command": f'python x.py "{sheet}" missing.pdf //evil/share/a.pdf'}}]))
        files = {f["name"]: f for f in json.loads(http("/api/pictures")[1])["files"]}
        check("files are listed with what happened to them", {n: (f["how"], f["plus"], f["minus"]) for n, f in files.items()} == {"a.py": ("changed", 3, 1), "b.md": ("changed", 0, 0), "run.exe": ("new", 2, 0), "sales 2026.xlsx": ("read", 0, 0), "page.png": ("read", 0, 0), "notes.txt": ("read", 0, 0)} or os.name != "nt" and "a.py" in files, files)
        diff = json.loads(http(f"/api/changes?agent={AID}&key={files['a.py']['key']}")[1])
        check("a file shows its changes, newest first", [p["lines"] for c in diff["changes"] for p in c["parts"]] == [["+<b>e</b>"], [" a", "-b", "+c", "+d"]] and files["a.py"]["calls"][-2:] == ["t3", "t4"], diff)
        check("files need the key", http(f"/api/changes?agent={AID}&key=0", key="nope")[0] == 403 and http("/api/file", {"agent": AID, "key": "0"}, key="nope")[0] == 403)
        check("only listed files can be opened", [http("/api/file", b)[0] for b in ({"agent": AID, "key": "999"}, {"agent": AID, "key": there}, {"agent": ["x"], "key": "0"}, {"path": there}, {"agent": AID, "key": files["a.py"]["key"]})] == [400] * 5)
        check("network addresses are never touched", [office.local(p, tmp) for p in ("//evil/share/a.docx", "\\\\evil\\share\\a.docx", "", "a\0b")] == [""] * 4 or os.name != "nt")
        ran, real = [], (office.subprocess.Popen, office.launch)
        office.subprocess.Popen, office.launch = lambda a, **k: ran.append(("start", a)), lambda p: ran.append(("app", p))
        try:
            for n in ("t.py", "t.bat", "t.exe", "t.lnk", "t.docm", "t", "t.txt", "t.exe.", "t.html", "t.svg", "t.xls", "a, b & %PATH%.exe"):
                try:
                    Path(tmp, n).write_text("x", encoding="utf-8")
                    ran.append((n, office.open_file(str(Path(tmp, n)))["how"]))
                except ValueError:
                    ran.append((n, "refused"))
            office.open_file(str(sheet))
        finally:
            office.subprocess.Popen, office.launch = real
        check("only documents go to their own app, programs are never started", [Path(p).name for k, p in ran if k == "app"] == ["t.txt", "sales 2026.xlsx"], ran)
        album, use = office.Pictures("none"), lambda **i: {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "p", "name": "mcp__ccd_turn__update_plan", "input": i}]}}
        said = lambda text: {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
        marks = lambda: "".join({"completed": "x", "in_progress": ">", "pending": "."}[x["status"]] for x in (album.plan or {"items": []})["items"])
        album.add(use(advance=True), 0)
        got = [album.plan]
        for step in (use(intro="Go", items=[{"content": c, "status": s} for c, s in zip("abcd", ("in_progress", "pending", "pending", "pending"))]), use(advance=True), use(done=[2, 3], start=4),
                     said("Plan:\n- [ ] Read the **files**\n- [ ] Fix it\n- [ ] Test"), said("Done.\n- [x] Read the files"), said("- [x] Something else entirely"), said("* [X] Fix it\n- [x] Test")):
            album.add(step, 0)
            got.append(marks())
        check("checklists follow the app's tool and an agent's own ticks", got == [None, ">...", "x>..", "xxx>", ">..", "x>.", "x>.", "xxx"], got)
        at = office.datetime(2026, 12, 28, 11, 0).timestamp()
        got = office.read_usage("Hi\n\nCurrent session: 62% used \u00b7 resets Dec 28, 2:10pm (America/Los_Angeles)\nCurrent week (all models): 49% used \u00b7 resets Jan 2, 2027, 5am (X)\nCurrent week (Opus): 7% used\n  90% of your usage was", at)
        check("Claude Code's own usage report is understood", [(x["name"], x["used"], x["resets"] and x["resets"] - at) for x in got] == [("5-hour limit", 62, 11400.0), ("Weekly, all models", 49, 410400.0), ("Weekly, Opus", 7, None)] and not office.read_usage("API key in use", at), got)
        album, got = office.Pictures(str(swapped)), []
        call = lambda name, **i: {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": name, "input": i}]}, "timestamp": "2026-01-01T00:00:00Z"}
        for step in (call("Bash", description="Step 2/3: too early"), said("- [ ] Read\n- [ ] Fix\n- [ ] Test"), call("Bash", description="Step 2/3: fix it"), call("Bash", description="Step 2 of 9: another list"), call("Bash", description="Look around"), call("Bash", description="step 3 of 3 - test"), call("SubagentHandback", message="Done.\n- [x] Read it all\n- [x] Fixed and tested")):
            album.add(step, 0)
            got.append(marks())
        check("steps named in commands and ticks in the final report count", got == ["", ">..", "x>.", "x>.", "x>.", "xx>", "xx"], got)
        class Desk:
            lead = office.Transcript(Path(tmp) / "none.jsonl")
        seen, me, claude = [], {"type": "user", "origin": {"kind": "human"}, "message": {"content": "Hi"}}, lambda text, stop: {"type": "assistant", "message": {"content": [{"type": "text", "text": text}], "stop_reason": stop}}
        for n, e in enumerate((me, claude("Looking", "tool_use"), claude("All **done**.", "end_turn"), me, claude("On it", "tool_use"))):
            Desk.lead.add({**e, "timestamp": f"2026-01-01T00:00:0{n}Z"})
            seen.append((office.Office.said(Desk) or {}).get("text"))
        check("an answer is news until the user writes or Claude works again", seen == [None, None, "All **done**.", None, None], seen)
        log = Path(tmp) / "clock.jsonl"
        row = lambda s, kind, content, **m: json.dumps({"type": kind, "message": {"content": content, **m}, "timestamp": f"2026-01-01T00:{s // 60:02}:{s % 60:02}Z"}) + "\n"
        call = lambda s, **i: row(s, "assistant", [{"type": "tool_use", "id": "c", "name": "x__update_plan" if i else "Bash", "input": i}], stop_reason="tool_use")
        back = lambda s: row(s, "user", [{"type": "tool_result", "tool_use_id": "c", "content": "ok"}])
        steps = lambda a, b: [{"content": "One", "status": a}, {"content": "Two", "status": b}]
        log.write_text(row(0, "user", "Go") + call(10, items=steps("in_progress", "pending")) + back(11) + call(20) + back(50) + call(55, advance=True) + back(56) + row(66, "assistant", [{"type": "text", "text": "Done"}], stop_reason="end_turn"), encoding="utf-8")
        timed = office.Pictures(log)
        timed.update()
        check("time is split into thinking and tools", timed.clock["turn"] == [34, 32] and timed.clock["over"], timed.clock)
        check("each step of a checklist has its own time", [x.get("spent") for x in timed.plan["items"]] == [45, 11], timed.plan)
        with open(log, "a", encoding="utf-8") as f:
            f.write(row(900, "user", "Next") + call(905, items=steps("completed", "in_progress")) + back(907))
        timed.update()
        check("waiting for the user does not count, and a new list keeps the times", timed.clock["turn"] == [5, 2] and timed.clock["all"] == [39, 34] and [x.get("spent") for x in timed.plan["items"]] == [45, 18], (timed.clock, timed.plan))
        used = [a if isinstance(a, str) else a[0] for k, a in ran if k == "start"]
        check("Windows programs are started by their full path", os.name != "nt" or used and all(re.match(r'"?[A-Za-z]:\\', a) for a in used), used)
        big = office.Pictures("none")
        big.add(json.loads(done("t9", {"type": "create", "filePath": there, "structuredPatch": [], "content": "x\n" * 9000})), 0)
        check("a huge new file is counted but not kept", [(f["plus"], len(list(office.edits(json.loads(done("t9", {"type": "create", "filePath": there, "structuredPatch": [], "content": "x\n" * 9000})))) [0][1][0]["lines"])) for f in big.files.values()] == [(9000, 3001)])
        check("a suggestion reaches Claude's desk", cli("suggest", "Show me  the draft")[1] == "ok" and json.loads(http("/api/agent?id=lead")[1])["suggest"]["text"] == "Show me the draft")
        check("a suggestion is one short sentence", cli("suggest", "x" * 161)[0] != 0 and cli("suggest", " ")[0] != 0)
        steps = json.loads(http("/api/agent?id=" + AID)[1])["events"]
        check("an edit shows its size", [(s["plus"], s["minus"]) for s in steps if s.get("call") == "t3"] == [(2, 1)], steps[-3:])
        ids = re.findall(r'\sid="([^"]+)"', http("/")[1])
        check("no two parts of the page share an id", len(ids) > 20 and len(ids) == len(set(ids)), sorted(i for i in set(ids) if ids.count(i) > 1))
        check("page served, no outside code", http("/")[0] == 200 and "src=\"http" not in http("/")[1])
    finally:
        for p in (server, listener):
            if p:
                p.kill()
                p.wait()

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory() as tmp:
    # two chats of the same project, each with its own office
    env, chats, procs = dict(os.environ, CLAUDE_CONFIG_DIR=tmp, DELEGATION_STATE_DIR=str(Path(tmp, "delegation")), CODEX_HOME=tmp), ("chat-one-0001", "chat-two-0002"), []
    folder = Path(tmp, "projects", "p")
    for c in chats:
        (folder / c).mkdir(parents=True)
        (folder / (c + ".jsonl")).write_text(rec("user", "<command-name>/clear</command-name>") + rec("user", f"Please help with {c}"), encoding="utf-8")

    def start(command, c):
        procs.append(subprocess.Popen([sys.executable, str(OFFICE), command, "--session", c], env=env, stdout=subprocess.PIPE, text=True))
        return procs[-1]

    def ask(url, path, body=None, key=None):
        base, own = url.split("/#k=")
        req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), {"X-Office-Key": key or own, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def rename(c, name):
        with open(folder / (c + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "custom-title", "customTitle": name, "sessionId": c}) + "\n")

    try:
        one, two = [start("serve", c).stdout.readline().strip() for c in chats]
        title = lambda url: ask(url, "/api/state")["session"]["title"]
        check("a chat without a name shows how it began", title(one) == "Please help with chat-one-0001", title(one))
        rename(chats[0], "First name")
        check("the chat's name is shown", title(one) == "First name", title(one))
        (folder / chats[0] / "custom-title.json").write_text(json.dumps({"customTitle": "Renamed in the app"}), encoding="utf-8")
        check("renamed in the app", title(one) == "Renamed in the app", title(one))
        rename(chats[0], "Renamed in the terminal")
        check("renamed in the terminal", title(one) == "Renamed in the terminal", title(one))
        rename(chats[0], "")
        check("an empty name changes nothing", title(one) == "Renamed in the terminal", title(one))
        check("two chats, two offices", one != two and title(two) == "Please help with chat-two-0002", (one, two))
        try:
            ask(two, "/api/state", key=one.split("#k=")[1])
            check("one office's key does not open the other", False)
        except urllib.error.HTTPError as e:
            check("one office's key does not open the other", e.code == 403, e.code)
        both = ask(one, "/api/offices")["offices"]
        check("all offices, from any of them", sorted(o["url"] for o in both) == sorted([one, two]) and [o["id"] for o in both if o.get("here")] == [chats[0]], both)
        codex = next(iter(sorted(HERE.parent.glob("*/scripts/delegate.py"))), None)
        if codex:
            for name, chat in (("job-a", chats[0]), ("job-b", chats[0]), ("job-c", chats[1])):
                job = Path(tmp, "delegation", "runs", name)
                job.mkdir(parents=True)
                (job / "chat").write_text(chat, encoding="utf-8")
                (job / "meta.json").write_text(json.dumps({"title": "Title of " + name}), encoding="utf-8")
            (Path(tmp, "delegation", "runs") / "job-a" / "live").write_text("1", encoding="utf-8")
            got = ask(one, "/api/state")["codex"]
            check("an office counts its own chat's Codex jobs", got == {"jobs": 2, "running": ["Title of job-a"]}, got)
            check("the list of offices tells it too", [o["codex"]["jobs"] for o in sorted(ask(one, "/api/offices")["offices"], key=lambda o: o["id"])] == [2, 1])
            procs.append(subprocess.Popen([sys.executable, str(codex), "view"], env=env, stdout=subprocess.PIPE, text=True))
            wing = procs[-1].stdout.readline().strip().split("&chat=")[0]
            check("its door leads to the Codex Wing, at this chat", ask(one, "/api/codex", {})["url"] == f"{wing}&chat={chats[0]}")
            kept, before = Path(tmp, "delegation", "codex-view.json"), time.time()
            good = kept.read_text(encoding="utf-8")
            kept.write_text('{"port": 9, "key": 5}', encoding="utf-8")
            try:
                got = ask(one, "/api/codex", {})
            except urllib.error.HTTPError as e:
                got = e.code
            kept.write_text(good, encoding="utf-8")
            check("a damaged address of the wing gives a clear answer in time", got == 400 and time.time() - before < 25, (got, time.time() - before))

        def finish(chat, text):
            with (folder / f"{chat}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "assistant", "uuid": text, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.999Z", time.gmtime()), "message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}) + "\n")
        def news():
            return next(o for o in ask(one, "/api/offices")["offices"] if o["id"] == chats[1])["lead"]["news"]
        check("nothing new in the other office yet", news() is None, news())
        time.sleep(1.1)
        finish(chats[1], "All finished over here.")
        time.sleep(1.1)
        fresh = news()
        check("another office sees that this one finished", fresh and fresh["text"] == "All finished over here.", fresh)
        ask(two, "/api/noticed", {"t": fresh["t"] if fresh else 0})
        check("and stops once it was seen there", news() is None, news())
        check("each with its own name", {o["id"]: o["title"] for o in both} == {chats[0]: "Renamed in the terminal", chats[1]: "Please help with chat-two-0002"}, both)
        try:
            ask(two, "/api/offices", key="nope")
            check("the list needs a key", False)
        except urllib.error.HTTPError as e:
            check("the list needs a key", e.code == 403, e.code)
        (Path(tmp) / "state" / "agent-office" / "chat-gone-0003.json").write_text(json.dumps({"port": 9, "key": "x"}), encoding="utf-8")
        (Path(tmp) / "state" / "agent-office" / "chat-junk-0004.json").write_text("[1", encoding="utf-8")
        check("closed and broken ones are left out", len(ask(one, "/api/offices")["offices"]) == 2)
        got = []

        class Impostor(BaseHTTPRequestHandler):  # another program on the port of an office that closed
            def do_GET(self):
                got.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"proof": "guess"}')

            def log_message(self, *a):
                pass

        fake = HTTPServer(("127.0.0.1", 0), Impostor)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        (Path(tmp) / "state" / "agent-office" / "chat-fake-0005.json").write_text(json.dumps({"port": fake.server_port, "key": "secret-key"}), encoding="utf-8")
        listed = len(ask(one, "/api/offices")["offices"])
        r = subprocess.run([sys.executable, str(OFFICE), "done", "r1", "--session", "chat-fake-0005"], env=env, capture_output=True, text=True, timeout=30)
        fake.shutdown()
        check("a key is never sent to another program on an old port", listed == 2 and len(got) >= 2 and "secret-key" not in str(got) and r.returncode, got)
        chrome = next((c for c in (shutil.which("chrome"), shutil.which("google-chrome"), shutil.which("msedge"), "C:/Program Files/Google/Chrome/Application/chrome.exe",
                                   "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome") if c and Path(c).exists()), None)
        if chrome:
            def browse(address, profile):  # the page as a real browser shows it after a few seconds
                return subprocess.run([chrome, "--headless", "--disable-gpu", "--no-first-run", f"--user-data-dir={Path(tmp, profile)}", "--virtual-time-budget=4000", "--dump-dom", address],
                                      capture_output=True, text=True, encoding="utf-8", timeout=60).stdout

            asked = []

            class Copycat(Impostor):  # the same page, but a server that does not know the key
                def do_GET(self):
                    asked.append((self.path, str(self.headers)))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write((HERE / "page" / "index.html").read_bytes() if self.path == "/" else b'{"proof": "guess"}')
                do_POST = do_GET

            fake = HTTPServer(("127.0.0.1", 0), Copycat)
            threading.Thread(target=fake.serve_forever, daemon=True).start()
            dom = browse(f"http://127.0.0.1:{fake.server_port}/#k=secret-key", "b1")
            fake.shutdown()
            check("the page never sends its key to another program", any(p.startswith("/api/hello?") for p, _ in asked) and "secret-key" not in str(asked) and re.search(r'id="notice"[^>]*>The office is closed\.', dom), asked)
            check("the page opens a real office", "Renamed in the terminal" in browse(one, "b2"))
        else:
            print("skip the page in a browser: no Chrome or Edge found")
        for n in range(40):  # addresses that never answer (nothing listens on port 9)
            (Path(tmp) / "state" / "agent-office" / f"chat-old-{n:04}.json").write_text(json.dumps({"port": 9, "key": "x"}), encoding="utf-8")
        before = time.time()
        many = len(ask(one, "/api/offices")["offices"])
        check("many old addresses stay within the page's patience", many == 2 and time.time() - before < 4, (many, time.time() - before))
        time.sleep(3)
        ask(one, "/api/offices")
        before = time.time()
        ask(one, "/api/offices")
        check("a closed one does not slow the next look", time.time() - before < 1, time.time() - before)
        ears = [start("listen", c) for c in chats]
        ask(two, "/api/request", {"action": "ask", "text": "Only for two"})
        heard = ears[1].communicate(timeout=20)[0]
        time.sleep(2.5)
        check("a message reaches only its own chat", "Only for two" in heard and ears[0].poll() is None and ask(one, "/api/state")["requests"] == [], heard)
        refused = urllib.request.Request(two.split("/#k=")[0] + "/api/close", b"{}", {"X-Office-Key": "wrong"})
        try:
            urllib.request.urlopen(refused, timeout=10)
        except urllib.error.HTTPError as e:
            check("closing an office needs its key", e.code == 403 and procs[1].poll() is None)
        ask(two, "/api/close", {})
        check("an office can be closed from its page", procs[1].wait(10) == 0)
        for _ in range(5):  # looks every two seconds, like the page
            left = [o["id"] for o in ask(one, "/api/offices")["offices"]]
            if left == [chats[0]]:
                break
            time.sleep(2)
        check("an office that closes leaves the list", left == [chats[0]], left)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory() as tmp:
    Path(tmp, "projects", "p").mkdir(parents=True)
    Path(tmp, "projects", "p", SID + ".jsonl").write_text("{}\n", encoding="utf-8")
    starts = [subprocess.Popen([sys.executable, str(OFFICE), "serve", "--session", SID], env=dict(os.environ, CLAUDE_CONFIG_DIR=tmp),
                               stdout=subprocess.PIPE, text=True) for _ in range(3)]
    found = {p.stdout.readline().strip() for p in starts}
    for p in starts:
        p.kill()
        p.wait()
    check("three starts at once give one office", len(found) == 1 and "#k=" in found.pop())

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory() as tmp:
    # files attached on the page, and an office that is updated while it is open
    Path(tmp, "projects", "p").mkdir(parents=True)
    Path(tmp, "projects", "p", SID + ".jsonl").write_text(rec("user", "Hello"), encoding="utf-8")
    copy = Path(shutil.copytree(HERE, Path(tmp, "copy"))) / "scripts" / "office.py"
    env, kept = dict(os.environ, CLAUDE_CONFIG_DIR=tmp, CODEX_HOME=tmp), Path(tmp, "state", "agent-office", "files")
    old = kept / "chat-old-0001" / "0123456789abcdef"
    other = old.parent / "not from the office"
    for d in (old, other):
        d.mkdir(parents=True)
        (d / "a.txt").write_text("x", encoding="utf-8")
        os.utime(d, (1e9, 1e9))
    run = lambda c: subprocess.Popen([sys.executable, str(copy), c, "--session", SID], env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    server, ear = run("serve"), None
    try:
        url = server.stdout.readline().strip()
        base, key = url.split("/#k=")

        def send(path, body=None, key=key, **headers):
            data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, data, {"X-Office-Key": key, **headers}), timeout=10) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()

        put = lambda name, data=b"\x89PNG picture": json.loads(send("/api/upload?name=" + urllib.parse.quote(name), data)[1])["id"]
        check("attaching needs the key", send("/api/upload?name=a.png", b"x", key="wrong")[0] == 403 and not (kept / SID).exists())
        ids = [put("../../..\\C:\\evil.png"), put("notes é.txt", b"x" * 3_000_000), put("NUL"), put("")]
        names = {i: [f.name for f in (kept / SID / i).iterdir()] for i in ids}
        check("an attached file stays in its own folder, whatever its name", all(len(n) == 1 for n in names.values()) and len(list(Path(tmp).rglob("*evil.png"))) == 1 and names[ids[1]] == ["notes é.txt"] and names[ids[2]] == ["_NUL"], names)
        check("a big file arrives whole", (kept / SID / ids[1] / "notes é.txt").stat().st_size == 3_000_000)
        check("a file that is too big is refused", send("/api/upload?name=a", b"x", **{"Content-Length": "100000001"})[0] == 400 and len(list((kept / SID).iterdir())) == 4)
        check("only files that were attached can be sent", all(send("/api/request", {"action": "ask", "text": "x", "files": f})[0] == 400 for f in (["../" + ids[0]], ["f" * 16], [5], "x", [ids[0]] * 11)))
        refused = [send("/api/request", {"action": "switch", **b})[0] for b in ({}, {"model": "gpt"}, {"model": "opus"}, {"effort": "huge"}, {"effort": ["low"]})]
        check("the chat can only be switched to a known model or effort", refused == [400] * 5, refused)
        check("a message can be only a file", send("/api/request", {"action": "ask", "files": ids[:2]})[0] == 200)
        ear = run("listen")
        line = json.loads(ear.communicate(timeout=20)[0].split("OFFICE REQUEST ")[1])
        check("Claude gets the paths of the files", [Path(f).read_bytes()[:3] for f in line["files"]] == [b"\x89PN", b"xxx"], line)
        shown = json.loads(send("/api/state")[1])["requests"][0]["files"]
        check("the page shows what was attached", [f["kind"] for f in shown] == ["image", "file"] and send("/api/media?key=" + shown[0]["key"]) == (200, b"\x89PNG picture"), shown)
        check("old attachments are cleared away, and nothing else", not old.exists() and (other / "a.txt").exists() and (kept / SID / ids[0]).exists())
        copy.write_text(copy.read_text(encoding="utf-8") + "\ndef half(", encoding="utf-8")
        time.sleep(7)
        fine = send("/api/state")[0] == 200
        text = copy.read_text(encoding="utf-8").replace("\ndef half(", "")
        for broken in ("pass\n", text.replace("\nif __name__ ==", "\n1 / 0\nif __name__ ==")):
            copy.write_text(broken, encoding="utf-8")
            time.sleep(8)
            fine = fine and send("/api/state")[0] == 200
        check("a half-written or broken update changes nothing", fine)
        for n in (1, 2):
            copy.write_text(text.replace('"page": int(', f'"updated": {n}, "page": int('), encoding="utf-8")
            for _ in range(50):
                time.sleep(0.5)
                try:
                    now = json.loads(send("/api/state")[1])
                except OSError:
                    continue
                if now.get("updated") == n:
                    break
            check(f"an updated office restarts itself at the same address, time {n}", now.get("updated") == n and server.poll() is None and [r["id"] for r in now["requests"]] == ["r1"], now)
        send("/api/request", {"action": "switch", "effort": "low"})
        lead = lambda: json.loads(send("/api/state")[1])["lead"]
        waits = lead()["effort"]
        send("/api/done", {"id": "r2", "note": "ok"})
        check("a switched chat shows the new effort at once, but not before it is done", (waits, lead()["effort"]) == ("", "low"), (waits, lead()["effort"]))
        with open(Path(tmp, "projects", "p", SID + ".jsonl"), "a", encoding="utf-8") as f:  # the next turn, after a change in the app itself
            for kind, content, more in (("user", "<task-notification>", {}), ("assistant", [{"type": "text", "text": "Hi"}], {"effort": "high"})):
                f.write(json.dumps({**json.loads(rec(kind, content)), **more, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.999Z", time.gmtime(time.time() + 1))}) + "\n")
        check("the next turn tells the real effort again", lead()["effort"] == "high", lead()["effort"])
        send("/api/close", {})
        check("and it can still be closed", server.wait(15) == 0)
    finally:
        try:
            send("/api/close", {})
        except OSError:
            pass
        for p in (server, ear):
            if p:
                p.kill()
                p.wait()

with tempfile.TemporaryDirectory() as tmp:  # the history and the shared conversation, without a server
    office.CLAUDE, office.STATE = Path(tmp), Path(tmp, "state")
    office.STATE.mkdir()
    home, old = Path(tmp, "projects", "p"), "chat-earlier-01"
    (home / old / "subagents").mkdir(parents=True)
    chat = home / (old + ".jsonl")
    def said(text, **more):
        return json.dumps({**json.loads(rec("user", text)), **more}) + "\n"
    human, note = {"origin": {"kind": "human"}}, {"origin": {"kind": "task-notification"}}
    queued = [json.dumps({"type": "attachment", "timestamp": "2026-01-02T03:04:05Z", "attachment": {"type": "queued_command", "prompt": p, **o}}) + "\n" for p, o in (("Also this", human), ("Agent finished", note))]
    chat.write_text(said("Fix the page", **human) + said("Agent is done", **note) + said("Summary of before", isCompactSummary=True) + said("Skill text", isMeta=True) + "".join(queued)
                    + rec("assistant", [{"type": "text", "text": "Looking"}], stop_reason="tool_use") + rec("assistant", [{"type": "text", "text": "Fixed."}], stop_reason="end_turn"), encoding="utf-8")
    (home / old / "subagents" / "agent-a1.jsonl").write_text(rec("user", "Check it") + rec("assistant", [{"type": "text", "text": "All good"}], stop_reason="end_turn"), encoding="utf-8")
    (home / "chat-no-agents-1.jsonl").write_text(rec("user", "hello"), encoding="utf-8")
    talk = [(c["who"], c["text"]) for c in office.Office(old).agent("lead")["chat"]]
    check("the office shows what was said in the chat, and only that", talk == [("me", "Fix the page"), ("me", "Also this"), ("them", "Fixed.")], talk)
    keep = chat.read_text(encoding="utf-8")
    chat.write_text(keep + rec("user", [{"type": "tool_result", "content": "x" * 2_100_000}]) + said("And this", **human), encoding="utf-8")
    talk = [c["text"] for c in office.Office(old).agent("lead")["chat"]]
    check("messages before a huge record are still found, once", talk == ["Fix the page", "Also this", "Fixed.", "And this"], talk)
    used, seen_by = [0], lambda path: office.handler(None, "k", used).allowed(types.SimpleNamespace(command="POST", path=path, headers={"Host": "127.0.0.1:5", "X-Office-Key": "k"}, server=types.SimpleNamespace(server_address=("", 5)), reply=lambda *a: None))
    quiet_calls = [seen_by(p) and used[0] for p in ("/api/take", "/api/seen", "/api/state?peek")]
    check("only a page keeps an office open, not Claude's listener", quiet_calls == [0, 0, 0] and seen_by("/api/state") and used[0] > 0, (quiet_calls, used))
    # what was sent along with the messages
    sent, png, enc = Path(tmp, "my files"), b"\x89PNG picture", lambda p: str(p).replace("\\", "/").replace(" ", "%20")
    sent.mkdir()
    for name in ("a.png", "b.png", "clip.mp4", "plan.pdf", "private.png", "page.svg"):
        (sent / name).write_bytes(png)
    pasted = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    result = lambda paths, **more: said([{"type": "tool_result", "tool_use_id": "s1", "content": "sent"}], toolUseResult={"caption": "Two files", "attachments": [{"path": str(p), "pathValidated": True} for p in paths]}, **more)
    chat.write_text(said([pasted], **human) + json.dumps({"type": "attachment", "timestamp": "2026-01-02T03:04:06Z", "attachment": {"type": "queued_command", "prompt": [pasted, {"type": "text", "text": "Busy?"}], **human}}) + "\n"
                    + said(f'@"{sent / "plan.pdf"}"\nRead this', **human) + result([sent / "a.png", sent / "lost.mp4"])
                    + rec("assistant", [{"type": "tool_use", "name": "mcp__visualize__show_widget", "input": {"title": "sales_chart"}}], stop_reason="tool_use")
                    + rec("assistant", [{"type": "text", "text": f"See ![b]({enc(sent / 'b.png')}), [a]({enc(sent / 'a.png')}), [film]({enc(sent / 'clip.mp4')}), [svg]({enc(sent / 'page.svg')}), [net](//server/share/x.png), [web](https://x.example/y.png)"}], stop_reason="end_turn"), encoding="utf-8")
    room = office.Office(old)
    talk = room.agent("lead")["chat"]
    kinds = [[(m["name"], m["kind"], m.get("again", False)) for m in c["media"]] for c in talk]
    check("a message can be only a picture", [(c["who"], c["text"]) for c in talk[:3]] == [("me", ""), ("me", "Busy?"), ("me", "Read this")], talk[:3])
    check("pictures sent while Claude was busy are found", {p["t"] for p in room.pictures() if not p["call"]} == {talk[0]["t"], talk[1]["t"]}, room.pictures())
    check("the conversation lists what was sent", kinds == [[], [], [("plan.pdf", "file", False)], [("a.png", "image", False), ("lost.mp4", "gone", False)], [("sales chart", "widget", False)],
                                                          [("b.png", "image", False), ("a.png", "image", True), ("clip.mp4", "video", False)]], kinds)
    keys = {m["name"]: m["key"] for c in talk for m in c["media"] if "key" in m}
    check("pictures and videos from the conversation are served", (room.media(keys["b.png"]), room.media(keys["clip.mp4"])) == (("image/png", png), ("video/mp4", png)))
    hidden = office.sent_file(str(sent / "private.png"))["key"]
    check("other files are not", [room.media(k) for k in (hidden, keys["plan.pdf"], keys["lost.mp4"], "", None, ["x"], str(sent / "private.png"))] == [None] * 7)
    opened_ones = []
    real_open, office.open_file = office.open_file, lambda path, show=False: opened_ones.append(path)
    room.open_file({"agent": "lead", "key": keys["plan.pdf"]})
    try:
        room.open_file({"agent": "lead", "key": hidden})
    except ValueError:
        opened_ones.append("refused")
    office.open_file = real_open
    check("a file you attached can be opened, others cannot", opened_ones == [str(sent / "plan.pdf"), "refused"], opened_ones)
    office.MAX_MEDIA, most = 3, office.MAX_MEDIA
    check("a file that is too big is a card, not a player", room.agent("lead")["chat"][-1]["media"][0]["kind"] == "file" and room.media(keys["b.png"]) is None)
    office.MAX_MEDIA = most
    before_big = chat.read_text(encoding="utf-8")
    (sent / "b.png").write_bytes(png[::-1])
    check("a picture that was replaced is loaded again", room.agent("lead")["chat"][-1]["media"][0]["v"] != talk[-1]["media"][0]["v"])
    one = office.Transcript(chat)
    one.add(json.loads(rec("assistant", [{"type": "text", "text": "Done"}], stop_reason="end_turn")))
    ended = one.end
    one.add(json.loads(said([pasted], **human)))
    check("a picture alone wakes Claude too", (ended, one.end) == ("done", None), (ended, one.end))
    one.add(json.loads(said(f'@"{sent / "a.png"}" and @"//server/share/x.png" and @"notes.txt"', **human)))
    # what Claude did between its messages, as the app sums it up
    use = lambda n, i, **g: {"type": "tool_use", "id": i, "name": n, "input": g}
    way, back = office.Transcript(sent / "none"), lambda i, **more: json.loads(rec("user", [{"type": "tool_result", "tool_use_id": i, "content": "x"}])[:-2] + "".join(f', "{k}": {json.dumps(v)}' for k, v in more.items()) + "}")
    turn = lambda blocks, stop="tool_use", mid="m1": way.add(json.loads(rec("assistant", blocks, stop_reason=stop, id=mid, model="claude-opus-5-6")[:-2] + ', "effort": "high"}'))
    turn([use("Bash", "c1", command="ls"), use("Read", "c2", file_path="C:\\a\\plan.png"), use("mcp__ccd_turn__update_plan", "c3")])
    way.add(back("c1", toolDenialKind="hook"))
    turn([{"type": "thinking", "thinking": "A short remark."}], mid="m2")
    turn([{"type": "thinking", "thinking": "Said twice"}], mid="m3")
    turn([{"type": "text", "text": "Said out loud"}], mid="m3")
    turn([{"type": "thinking", "thinking": "long " * 200}, use("Bash", "c4", command="ls")], mid="m4")
    way.add(back("c4", toolUseResult={"backgroundTaskId": "b1"}))
    turn([{"type": "text", "text": "Done"}], "end_turn", "m5")
    got = [[(x["sum"], x.get("name"), x.get("blocked", False)) for x in f["steps"]] if f["who"] == "did" else f["text"] for f in way.flow]
    check("the steps between two messages are summed up", got == [[("run", None, True), ("read", "plan.png", False)], "A short remark.", "Said out loud", [("run", None, False)]], got)
    check("the model and the effort are known", (way.model, way.effort, office.model_name("claude-opus-4-1-20250805"), office.model_name("claude-sonnet-4-20250514"), office.model_name("<synthetic>")) == ("Opus 5.6", "high", "Opus 4.1", "Sonnet 4", ""), (way.model, way.effort))
    way.add(back("c5", toolUseResult={"backgroundTaskId": "b2"}))
    running = dict(way.tasks)
    way.add(json.loads(rec("user", "<task-notification><task-id>b1</task-id> <task-id>b2</task-id></task-notification>")[:-2] + ', "origin": {"kind": "task-notification"}}'))
    turn([use("Bash", ["odd"], command="ls"), use("Bash", "c6", command="ls")], mid="m6")
    way.add(back("c6", toolDenialKind="hook"))
    check("an odd record does not hide a good one", [(x["call"], x.get("blocked", False)) for x in way.flow[-1]["steps"]] == [("", False), ("c6", True)], way.flow[-1])
    safe = [office.safe_name(n) for n in ("NUL .a.txt", "COM¹.txt", "conout$.txt", "🌍" * 100 + ".txt", "console.txt")]
    check("no attached file gets a name that a system keeps for itself", [n[0] for n in safe[:3]] == ["_"] * 3 and len(safe[3].encode()) < 200 and safe[3].endswith(".txt") and safe[4] == "console.txt", safe)
    way.add(json.loads(rec("assistant", [{"type": "text", "text": "x"}], model="claude-opus-5-6", stop_reason="end_turn", usage={"input_tokens": 2, "cache_read_input_tokens": 292637, "cache_creation_input_tokens": 150, "output_tokens": 570})))
    way.add(json.loads(rec("assistant", [{"type": "text", "text": "x"}], model="<synthetic>", stop_reason="end_turn", usage={"input_tokens": 0, "output_tokens": "odd"})))
    check("the context meter counts what the last request held", (way.context, way.model_id) == (292789, "claude-opus-5-6"), (way.context, way.model_id))
    check("background commands are counted until they end", (running, way.tasks) == ({"b1": True, "b2": True}, {"b1": False, "b2": True}), way.tasks)
    (sent / "PROJECTS.md").write_text("x", encoding="utf-8")
    found = [office.as_shown(m) for m in office.linked("[a](PROJECTS.md:42) [b](https://x.example/a.md) [c](run.exe) [d](javascript:a.md)", (str(sent),))]
    check("a link to a file and line is known", [(f["ref"], f["kind"], f["name"]) for f in found] == [("PROJECTS.md:42", "file", "PROJECTS.md")], found)
    check("only what became an attachment leaves the text", (one.chat[-1]["text"], len(one.chat[-1]["media"])) == ('and @"//server/share/x.png" and @"notes.txt"', 1), one.chat[-1])
    one.add({**json.loads(rec("user", [{"type": "tool_result", "content": "x"}])), "toolUseResult": {"attachments": [{"path": str(sent / "a.png"), "pathValidated": "false"}, 5]}})
    check("a file that was not really sent is left out", len(one.chat) == 3, one.chat)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(Path(tmp, "joined")), str(sent)], capture_output=True, timeout=20)
        check("a folder that is a link to another one is refused", os.path.isfile(Path(tmp, "joined", "a.png")) and not office.nearby(str(Path(tmp, "joined", "a.png"))) and bool(office.nearby(str(sent / "a.png"))))
        os.rmdir(Path(tmp, "joined"))
    homes = [Path(tmp, "first"), Path(tmp, "next")]
    for h in homes:
        h.mkdir()
        (h / "plot.png").write_bytes(png)
    at = lambda line, folder: json.dumps({**json.loads(line), "cwd": str(folder)}) + "\n"
    chat.write_text(at(said("Go", **human), homes[0]) + rec("user", [{"type": "tool_result", "content": "x" * 2_100_000}]) + at(rec("assistant", [{"type": "text", "text": "[plot](plot.png)"}], stop_reason="end_turn"), homes[1]), encoding="utf-8")
    long_one = office.Office(old)
    got = [m["path"] for c in long_one.agent("lead")["chat"] for m in c["media"]]
    check("links start in the chat's first folder, also in a long chat", got == [str(homes[0] / "plot.png")], got)
    chat.write_text(said("New chat", **human), encoding="utf-8")
    check("a chat that was replaced forgets its files", [c["text"] for c in long_one.agent("lead")["chat"]] == ["New chat"] and long_one.media(office.sent_file(got[0])["key"]) is None)
    chat.write_text(before_big + rec("user", [{"type": "tool_result", "content": "x" * 2_100_000}]), encoding="utf-8")
    again = [[m["name"] for m in c["media"]] for c in office.Office(old).agent("lead")["chat"]]
    check("files sent before a huge record are still found", again == [[m[0] for m in k] for k in kinds], again)
    chat.write_text(keep, encoding="utf-8")
    h = office.history()
    check("the history has chats with agents only", [(e["id"], e["project"], len(e["agents"]), e["stored"]) for e in h] == [(old, "demo", 1, True)], h)
    check("the history says what was found", h[0]["agents"][0]["found"] == "All good", h)
    helper = home / old / "subagents" / "agent-a1.jsonl"
    with open(helper, "a", encoding="utf-8") as f:
        f.write("[" * 100_000 + "\n" + rec("user", "Look again") + rec("assistant", [{"type": "text", "text": "Better now"}], stop_reason="end_turn"))
    os.utime(helper, (time.time() + 60, time.time() + 60))
    check("an agent that finishes on its own updates the history", office.history()[0]["agents"][0]["found"] == "Better now")
    book = office.STATE / "history.json"
    newer = json.loads(book.read_text(encoding="utf-8"))
    newer[old]["title"], newer[old]["stamp"][0] = "Newer name", time.time() + 999
    newer["chat-odd-0001"], newer["chat-odd-0002"] = {"last": None}, 5
    chat.unlink()
    book.write_text(json.dumps(newer), encoding="utf-8")
    h = office.history()
    check("another office's newer entry wins, and broken entries are dropped", [e["title"] for e in h] == ["Newer name"], h)
    office.summaries.clear()
    h = office.history()
    check("a chat that Claude Code deleted stays in the history", [(e["id"], e["stored"]) for e in h] == [(old, False)], h)
    (office.STATE / "history.json").write_text("[broken", encoding="utf-8")
    check("a damaged history file does no harm", office.history() == [])
    app, went = Path(tmp, "app"), []
    office.app_folders, office.launch = (lambda: [app, Path(tmp, "missing")]), went.append
    (app / "claude-code-sessions" / "o" / "u").mkdir(parents=True)
    (app / "claude-code-sessions" / "o" / "u" / "local_app-id-0001.json").write_text(json.dumps({"cliSessionId": old}), encoding="utf-8")
    (app / "claude-code-sessions" / "o" / "u" / "local_app-id-0002.json").write_text("[5", encoding="utf-8")
    office.app_seen[0] = 0
    office.open_chat(old)
    check("a chat opens in the desktop app", went == ["claude://claude.ai/epitaxy/local_app-id-0001"], went)
    put = lambda who, name, value, everywhere=False: office.set_setting(who, {"name": name, "value": value, "all": everywhere})
    fresh = office.settings("chat-set-0001")
    put("chat-set-0001", "talk", False, True), put("chat-set-0001", "volume", 20), put("chat-set-0001", "motion", False), put("chat-set-0001", "motion", None), put("chat-set-0001", "opens", False, True)
    a, b = office.settings("chat-set-0001"), office.settings("chat-set-0002")
    check("settings hold for all offices, or for one until it follows again", fresh["all"]["talk"] and fresh["all"]["opens"] and not fresh["here"] and a["here"] == {"volume": 20} and not b["here"] and a["all"] == b["all"] and not a["all"]["talk"] and a["all"]["volume"] == 60 and (office.STATE / "off").exists(), (a, b))
    refused = 0
    for name, value, everywhere in (("talk", 1, True), ("volume", 101, True), ("volume", True, True), ("talk", None, True), ("opens", False, False), ("../x", True, True), (["talk"], True, True), (None, None, False)):
        try:
            put("chat-set-0001", name, value, everywhere)
        except ValueError:
            refused += 1
    check("odd settings are refused", refused == 8 and office.settings("chat-set-0001") == a, refused)
    (office.STATE / "prefs.json").write_text('{"all": {"talk": "x"}, "chats": 5}', encoding="utf-8")
    check("a damaged settings file does no harm", office.settings("chat-set-0001")["all"]["talk"] is True and put("chat-set-0001", "talk", False)["here"] == {"talk": False})
    refused = 0
    for odd in ("chat-unknown-1", "https://evil.example", ["x"], {"a": 1}):
        try:
            office.open_chat(odd)
        except ValueError:
            refused += 1
    check("only chats the app knows can be opened", refused == 4 and len(went) == 1, went)
    shut = office.STATE / "chat-shut-0001.json"
    shut.write_text(json.dumps({"port": 9, "key": "x"}), encoding="utf-8")
    office.gone["chat-shut-0001"] = (shut.stat().st_mtime, 0)  # found closed a while ago, so it is time to ask again
    office.peek, office.summary = lambda session: time.sleep(1.2), lambda s, info: {"id": "", "title": ""}
    before = time.time()
    office.all_offices(types.SimpleNamespace(session="chat-look-0001", lock=threading.Lock(), state=dict), {"port": 1, "key": "k"})
    check("asking a closed office again holds nobody up", time.time() - before < 1, time.time() - before)

print(f"\n{ok} passed, {bad} failed")
sys.exit(bool(bad))
