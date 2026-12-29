#!/usr/bin/env python3
"""Self-test for scripts/codexview.py: wording, reading a recorded run, and the local server. Free, takes seconds.
How it follows a run that is still going is tested in test_delegate.py. Uses a temp DELEGATION_STATE_DIR."""
import http.client, json, os, sys, tempfile, threading, time
from pathlib import Path

STATE = Path(tempfile.mkdtemp(prefix="codexview-test-"))
os.environ["DELEGATION_STATE_DIR"] = str(STATE)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import codexview as cv  # noqa: E402
import delegate as dg  # noqa: E402

passed = failed = 0


def ok(name, cond):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(("  ok   " if cond else "  FAIL ") + name)


print("1. commands in plain words")
PS = '"C:\\\\Windows\\\\v1.0\\\\powershell.exe" -Command '
for raw, want in [
    (PS + "'git diff --stat; git diff'", "Looking at what was changed"),
    (PS + '"$n=0; Get-Content -LiteralPath scripts/office.py | ForEach-Object { $n++ }"', "Reading office.py"),
    (PS + "'python -m pytest -q test_calc.py'", "Running the tests"),
    ("bash -lc 'python3 tests/test_x.py'", "Running the tests"),
    ("npm test", "Running the tests"),
    (PS + "\"@'\nimport sys\n'@ | python -\"", "Trying something out with a small script"),
    ("python scripts/build.py --all", "Running build.py"),
    (PS + "'rg -n \"seed value\" src'", "Searching the code for “seed value”"),
    (PS + "'Select-String -Path x.py -Pattern \"def a|cat b.py\"'", "Searching the code"),
    (PS + "'Get-Content test_calc.py'", "Reading test_calc.py"),
    ("cat a.py b.py c.py d.py", "Reading a.py, b.py, c.py and 1 more"),
    ("ls -la", "Looking through the folders"),
    (PS + "'function Show-Source {1}; Show-Source x.ts'", "Running a command"),
    ("", "Running a command"),
]:
    got = cv.describe(raw)[1]
    ok(want, got == want)
    got == want or print("       got:", got)

print("2. reading a run")
now, rid = time.time(), "20260102-030405-rev"
rd = STATE / "runs" / rid
rd.mkdir(parents=True)
item = lambda kind, **i: {"type": kind, "item": i}
events = [
    item("item.completed", id="1", type="agent_message", text="I check the change.\n- [ ] Read it\n- [ ] Test it"),
    item("item.completed", id="2", type="agent_message", text="Step 1/2: Reading <b>the change</b> first."),
    item("item.started", id="3", type="command_execution", command="cat a.py", status="in_progress"),
    item("item.completed", id="3", type="command_execution", command="cat a.py", aggregated_output="x\x1b[31m\r\ny", exit_code=0),
    item("item.completed", id="4", type="file_change", changes=[{"path": "C:\\p\\\x1b[31mcalc.py", "kind": "update"}]),
    item("item.completed", id="5", type="reasoning", text="Maybe the rounding is off."),
    item("item.completed", id="6", type="agent_message", text='{"summary": "x"}', phase="final_answer"),
]
write = lambda t0: (rd / "events.jsonl").write_text("".join(f"{t0 + i}\t{json.dumps(e)}\n" for i, e in enumerate(events)), encoding="utf-8")
write(now - 10)
(rd / "meta.json").write_text(json.dumps({"id": rid, "title": "My job", "mode": "review", "model": "m", "effort": "high", "project": "p", "started": now - 12, "timeout": 900}))
(rd / "brief.md").write_text("rules\n--- BRIEF ---\nContext: none\nGoal: Check the change. Be quick.\n", encoding="utf-8")
(rd / "live").write_text(str(now + 900))
d = cv.detail(rid)
ok("a running job: state, goal and time limit", d["state"] == "working" and d["goal"] == "Check the change. Be quick." and round(d["deadline"] - now) == 888 and not d["quiet"])
ok("messages lose the checklist and step number, the final answer is left out", [s["text"] for s in d["steps"]] == ["I check the change.", "Reading <b>the change</b> first.", "Reading a.py", "Editing calc.py", "Maybe the rounding is off."])
ok("the checklist follows the step it says it is on", [(x["text"], x["status"]) for x in d["plan"]] == [("Read it", "in_progress"), ("Test it", "pending")])
ok("a step's command and clean output", cv.step(rid, 2) == {"code": "cat a.py", "out": "x\ny", "exit": 0, "running": False})
write(now - 200)
cv.read.clear()  # a real record only grows
(rd / "meta.json").write_text((rd / "meta.json").read_text().replace(str(now - 12), str(now - 210)))
ok("a long silence is noticed", cv.detail(rid)["quiet"])
os.utime(rd / "live", (now - 60,) * 2)
ok("a job whose process is gone counts as cut off", cv.detail(rid)["state"] == "cut" and cv.runs()[0]["state"] == "cut")
(rd / "done").touch()
os.utime(rd / "live")  # goes on until the result is out
ok("between the end and the result it is finishing", cv.detail(rid)["state"] == "finishing")
(rd / "result.json").write_text(json.dumps({"summary": "One problem.", "findings": [{"severity": "high", "title": "Bad sum"}], "files_changed": [], "tests_run": [], "open_questions": []}))
(rd / "end.json").write_text(json.dumps({"status": "ok", "seconds": 7}))
dg.append_log(rid, "2026-01-02 03:04", "review", "p", "ok", 7, "My job", "m", "high", "1200 tokens")
dg.append_log("20250101-000000-inv", "2025-01-01 00:00", "investigate", "p", "usage-limit", 3, "Old job")
dg.append_log("outcome", rid, "useful", "real bug")
r, old = cv.runs()
ok("the history joins the log, the answer and Claude's verdict", (r["state"], r["found"], r["verdict"], r["note"], r["tokens"], r["secs"]) == ("done", 1, "useful", "real bug", 1200, 7))
ok("a job whose folder is gone stays in the history", old["title"] == "Old job" and old["state"] == "failed" and not old.get("open"))
odd = STATE / "runs" / "20240101-000000-rev"
odd.mkdir()
(odd / "result.json").write_text('{"findings": [1, {"title": 2}], "summary": null}')
(odd / "events.jsonl").write_bytes(b'x\n1.0\t[]\n1.0\t{"item": 3}\n1.0\t{"type":"item.completed","item":{"type":"agent_message","text":null}}\n1.0\t{"cut')

old = STATE / "runs" / "20250202-000000-rev"
old.mkdir()
(old / "codex.log").write_text("ERROR: slow")
dg.append_log(old.name, "2025-02-02 00:00", "review", "p", "timeout", 900, "Late job")
ok("a failed job from before the view does not look finished", cv.detail(old.name)["state"] == "failed" and cv.detail(odd.name)["state"] == "done")
t = time.time()
ok("the job is found below empty lines", cv.goal("\n" * 40000 + "Goal: Find it.", "") == "Find it.")
cv.describe("cat " + "-" * 200000)
cv.describe("cat " + "a." * 100000)
ok("long odd input does not slow the page down", time.time() - t < 1)

print("3. the server")
key = "k" * 32
server = cv.office.Server(("127.0.0.1", 0), cv.handler(key, [0]))
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]


def ask(path, body=None, key=key, host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET" if body is None else "POST", path, body, {"X-Office-Key": key, "Host": host or f"127.0.0.1:{port}"})
    r = c.getresponse()
    got = r.read()
    c.close()
    return r.status, got


page = ask("/", key="")
ok("the page needs no key and carries the office's drawing code", page[0] == 200 and all(x in page[1] for x in (b"function sitter(", b"const CLAUDE", b"function deskTop(", b"function monitor(", b"const Z ")) and b"/*OFFICE ART*/" not in page[1])
ok("every call needs the right key", [ask(x, key="wrong")[0] for x in ("/api/state", f"/api/run?id={rid}", f"/api/raw?id={rid}&what=log")] == [403] * 3 and ask("/api/stop", "{}", key="")[0] == 403)
ok("another host name is refused", ask("/api/state", host="evil.example")[0] == 403)
ok("state, run, step and raw text are served", [ask(x)[0] for x in ("/api/state", f"/api/run?id={rid}", f"/api/step?id={rid}&n=2", f"/api/raw?id={rid}&what=brief")] == [200] * 4)
ok("nothing outside the runs is served", [ask(x)[0] for x in ("/api/run?id=..", "/api/raw?id=../..&what=log", f"/api/raw?id={rid}&what=../../log.tsv", f"/api/step?id={rid}&n=99", f"/api/step?id={rid}&n=-1", f"/api/step?id={rid}&n=%C2%B2", "/x")] == [404] * 7)
ok("a finished job cannot be stopped, and odd requests are refused", [ask("/api/stop", b)[0] for b in (json.dumps({"id": rid}), json.dumps({"id": "../x"}), "{", "[]", "")] == [400, 400, 400, 404, 404] and not (rd / "stop").exists())
ok("a damaged run still opens", ask(f"/api/run?id={odd.name}")[0] == 200 and ask("/api/state")[0] == 200)
(rd / "chat").write_text("../../secret")
ok("a damaged chat note is ignored", cv.chat_of(rd) == "")
(rd / "chat").write_text("chat-0001-test")
state = json.loads(ask("/api/state?chat=chat-0001-test")[1])
ok("a job belongs to its chat, also when that chat is no longer stored", next(r for r in state["runs"] if r["id"] == rid)["chat"] == "chat-0001-test" and state["chats"]["chat-0001-test"] == {"title": "", "project": ""} and state["office"] is None)
ok("an odd chat name is not looked up", "../x" not in json.loads(ask("/api/state?chat=../x")[1])["chats"] and not cv.door("../x"))
(rd / "chat").write_bytes(b"chat-0001-\x00test")
ok("a chat note with control characters is damaged too", cv.chat_of(rd) == "")
(rd / "chat").write_text("chat-0001-test")
bad = {"20240303-000000-rev": ("{}", None), "20240304-000000-rev": (json.dumps({"id": rid, "title": "Wrong ID", "started": "x", "timeout": []}), None), "20240305-000000-rev": (json.dumps({"title": "Odd end"}), "[]"), "20240306-000000-rev": ("[" * 200000, None)}
for name, (meta, end) in bad.items():
    folder = STATE / "runs" / name
    folder.mkdir()
    (folder / "meta.json").write_text(meta)
    end and (folder / "end.json").write_text(end)
code, got = ask("/api/state")
ids = [r["id"] for r in json.loads(got)["runs"]] if code == 200 else []
ok("damaged jobs do not hide the others, and a job goes by its folder's name", len(ids) == len(set(ids)) and {rid, "20240304-000000-rev", "20240305-000000-rev"} <= set(ids))
ok("damaged jobs still open", [ask(f"/api/run?id={n}")[0] for n in bad] == [200] * 4)
cv.OFFICES = STATE / "offices"
cv.OFFICES.mkdir()
home = cv.office.Server(("127.0.0.1", 0), type("Home", (cv.BaseHTTPRequestHandler,), {"log_message": lambda *a: None, "do_GET": lambda h: (h.send_response(200), h.end_headers(), h.wfile.write(json.dumps(
    {"proof": cv.office.proof("office-key", h.server.server_address[1], h.path[-32:])} if "hello" in h.path else {"session": {"id": "chat-0001-test"}}).encode()))}))
threading.Thread(target=home.serve_forever, daemon=True).start()
(cv.OFFICES / "chat-0001-test.json").write_text(json.dumps({"port": home.server_address[1], "key": "office-key"}))
cv.doors.clear()  # it was closed a moment ago
ask("/api/state?chat=chat-0001-test")
time.sleep(1)
code, got = ask("/api/state?chat=chat-0001-test")
ok("the page is told that the office is open, but not its key", json.loads(got)["office"] == "chat-0001-test" and b"office-key" not in got)
code, got = ask("/api/office?chat=chat-0001-test")
ok("the way back is looked up when it is used", code == 200 and json.loads(got)["url"] == f"http://127.0.0.1:{home.server_address[1]}/#k=office-key")
home.shutdown()
home.server_close()
ok("a closed office gives no address, though it was open a moment ago", ask("/api/office?chat=chat-0001-test")[0] == 404 and ask("/api/office?chat=../x")[0] == 404)
for info in ({"port": port, "key": 5}, {"port": "x", "key": "k"}, [], None):
    (cv.OFFICES / "chat-0002-test.json").write_text(json.dumps(info))
    cv.doors.clear()
    for _ in range(3):
        code = ask("/api/state?chat=chat-0002-test")[0]
        time.sleep(0.1)
    ok(f"a damaged address does no harm: {json.dumps(info)[:20]}", code == 200)
server.shutdown()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
