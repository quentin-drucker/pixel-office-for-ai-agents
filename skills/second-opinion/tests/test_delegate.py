#!/usr/bin/env python3
"""Self-test for scripts/delegate.py. Deterministic checks always run (no Codex call, no quota used).
  python test_delegate.py          guards, policy, classification, log (seconds, free)
  python test_delegate.py --live   also real Codex runs in a throwaway repo: review, implement, timeout (uses ChatGPT quota)
Never touches ~/.claude/state: uses a temp DELEGATION_STATE_DIR."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

D = Path(__file__).resolve().parent.parent / "scripts" / "delegate.py"
W = Path(tempfile.mkdtemp(prefix="deleg-test-"))
ENV = dict(os.environ, DELEGATION_STATE_DIR=str(W / "state"), CLAUDE_CODE_SESSION_ID="chat-0001-test")
ENV.pop("AGENT_DELEGATION_DEPTH", None)
passed = failed = 0


def ok(name, cond):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(("  ok   " if cond else "  FAIL ") + name)


PICK = ["--model", "fake-model", "--effort", "low"]


def run(*args, env=None, stdin=None):
    if args[0] == "run" and "--model" not in args:
        args += tuple(PICK)
    p = subprocess.run([sys.executable, str(D), *args], capture_output=True, text=True, encoding="utf-8",
                       env=env or ENV, input=stdin)
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode, p.stdout


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


# throwaway project with a planted bug: median() is wrong for even-length input
P = W / "proj"
P.mkdir()
(P / "stats.py").write_text("def median(xs):\n    s = sorted(xs)\n    return s[len(s) // 2]\n", encoding="utf-8")
(P / "test_stats.py").write_text("from stats import median\n\ndef test_odd():\n    assert median([3, 1, 2]) == 2\n", encoding="utf-8")
git("init", "-q", cwd=P); git("add", "-A", cwd=P)
git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=P)
brief = W / "brief.md"
brief.write_text("Objective: say OK.\n", encoding="utf-8")

print("1. guards (no Codex call)")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief), env=dict(ENV, AGENT_DELEGATION_DEPTH="1"))
ok("recursion blocked inside a delegated agent (exit 3)", rc == 3 and r["error"] == "recursion")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", "-", stdin="token sk-proj-" + "a" * 30)
ok("secret in brief refused (exit 4)", rc == 4 and r["error"] == "secret-in-brief")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", "-", stdin="   ")
ok("empty brief is a usage error (exit 2)", rc == 2)
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief), "--image", str(W / "nope.png"))
ok("missing --image file refused before any Codex call (exit 2)", rc == 2 and "image" in r.get("hint", r.get("error", "")) + json.dumps(r))
(P / "AGENTS.md").write_text("# x\n\n- External agents: off\n", encoding="utf-8")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief), "--manual")
ok("project 'external agents: off' blocks even manual runs", rc == 4 and r["error"] == "disabled-for-project")
(P / "AGENTS.md").write_text("# x\n\nexternal-agents: `ask`\n", encoding="utf-8")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief))
ok("project 'ask' blocks autonomous runs", rc == 4 and r["error"] == "needs-user-request")
rc, r = run("status", "--cd", str(P / "."))
ok("status reports project policy", r["project_policy"] == "ask")
(P / "AGENTS.md").unlink()
run("auto", "off")
rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief))
ok("device auto-off blocks autonomous runs", rc == 4 and r["error"] == "auto-off")
run("auto", "on")
rc, r = run("status")
ok("auto back on", r["autonomous"] == "on")
nogit = W / "plain"; nogit.mkdir()
rc, r = run("run", "--mode", "implement", "--cd", str(nogit), "--title", "t", "--brief", str(brief))
ok("implement outside git refused", rc in (2, 5) and r["status"] in ("error",))

p = subprocess.run([sys.executable, str(D), "run", "--mode", "review", "--cd", str(P), "--title", "t", "--brief", str(brief)], capture_output=True, text=True, env=ENV)
ok("a run without a chosen model and effort is refused", p.returncode == 2 and "--model" in p.stderr and "--effort" in p.stderr)
home = W / "codex-home"; home.mkdir()
(home / "models_cache.json").write_text('{"models": [{"slug": "big", "description": "top", "visibility": "list"}, {"slug": "old", "visibility": "hide"}]}', encoding="utf-8")
rc, r = run("status", env=dict(ENV, CODEX_HOME=str(home)))
ok("status lists the models that can be picked", r["models"] == [{"model": "big", "description": "top"}])
rc, r = run("status", env=dict(ENV, CODEX_HOME=str(W / "nowhere")))
ok("status works without a model list", rc == 0 and r["models"] == [])

print("2. classification and log")
sys.path.insert(0, str(D.parent))
import delegate as dg  # noqa: E402
mcp = "WARN codex_mcp_startup: MCP server unavailable reason=\"authentication required; 401\"\n"
ok("MCP auth noise is ignored", dg.classify(mcp + "ERROR: something odd") == (7, "failed"))
ok("usage limit detected", dg.classify(mcp + "ERROR: You've hit your usage limit. Try again at 5pm.")[1] == "usage-limit")
ok("signed out detected", dg.classify("ERROR: Not logged in. Run codex login")[1] == "auth")
ok("unsupported model detected", dg.classify("ERROR: The 'x' model is not supported when using Codex with a ChatGPT account.")[1] == "model-unsupported")
use = lambda u: "1.0\t" + json.dumps({"type": "turn.completed", "usage": u}) + "\n"
ok("tokens: cached input is left out, turns add up", dg.tokens_used(2 * use({"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 5})) == 90)
ok("tokens: odd or missing figures count as unknown", [dg.tokens_used(x) for x in ("", "junk\n", use(None), use({"input_tokens": "x", "output_tokens": 1}), "1.0\t[]\n")] == [None] * 5)
read = "1.0\t" + json.dumps({"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "usage limit 429"}})
ok("words in a file Codex read are not taken for an error", dg.classify(dg.failure_text(read))[1] == "failed")
read = "1.0\t" + json.dumps({"type": "item.completed", "item": {"aggregated_output": "rate limit\u2028x"}}, ensure_ascii=False)
ok("other line signs inside an event do not split it", dg.failure_text(read) == "")
ok("an error event is recognized", dg.classify(dg.failure_text(read + "\n1.0\t" + json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})))[1] == "usage-limit")
ok("policy regex ignores prose mentions", dg.POLICY.search("Projects can set external agents: off in AGENTS.md") is None)
run("outcome", "X1", "useful", "found real bug")
ok("outcome recorded", "X1\tuseful" in (W / "state" / "log.tsv").read_text(encoding="utf-8"))

print("3. watching a run live (fake Codex, no quota)")
fake = W / "fake.py"
fake.write_text(r"""import json, sys, time
from pathlib import Path
brief = sys.stdin.read()
say = lambda s: print(s, file=sys.stderr, flush=True)
def event(kind, **item): print(json.dumps({"type": kind, "item": item}), flush=True)
if "FAIL FAST" in brief:
    say("ERROR: startup problem")
    print("ERROR: Not logged in")
    for i in range(90): say(f"diagnostic {i}")
    sys.exit(1)
event("item.completed", id="1", type="agent_message", text="I will check it.\n- [ ] Read the code\n- [ ] Run the tests")
event("item.completed", id="2", type="agent_message", text="Step 1/2: first message")
event("item.started", id="3", type="command_execution", command="cat big.txt")
event("item.completed", id="3", type="command_execution", command="cat big.txt", aggregated_output="dump " * 50, exit_code=0)
event("item.started", id="4", type="command_execution", command="pytest -q")
gate = Path(__file__).with_name("go")
for _ in range(300):
    if gate.exists(): break
    time.sleep(0.1)
event("item.completed", id="4", type="command_execution", command="pytest -q", aggregated_output="", exit_code=1)
event("item.completed", id="5", type="agent_message", text="Step 2/2: \x1b[2J\x1b[Hlast message caf\u00e9")
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 20000, "cached_input_tokens": 8000, "output_tokens": 345}}), flush=True)
Path(__file__).with_name("argv").write_text(" ".join(sys.argv[1:]))
Path(sys.argv[sys.argv.index("-o") + 1]).write_text('{"summary": "done"}')
""", encoding="utf-8")
launcher = W / ("codex.cmd" if os.name == "nt" else "codex.sh")
launcher.write_text(f'@"{sys.executable}" -X utf8 "{fake}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{sys.executable}" -X utf8 "{fake}" "$@"\n')
launcher.chmod(0o755)
patched = (f"import sys; sys.path.insert(0, {str(D.parent)!r}); import delegate as d; d.resolve = lambda: ({str(launcher)!r}, None); "
           "d.sign_in = lambda b: 'chatgpt'; d.main()")
pipe = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
shown = W / "watch.txt"
watcher = subprocess.Popen([sys.executable, "-X", "utf8", str(D), "watch"], env=ENV, stdout=open(shown, "wb"))  # started first: must wait for the run
see = lambda: shown.read_text(encoding="utf-8")


def wait_for_waiting():
    """The watcher must be looking before the run starts, or it has no reason to say that it waits."""
    for _ in range(100):
        if "Waiting for" in see():
            return
        time.sleep(0.1)


wait_for_waiting()
brief.write_text("Objective: say OK.\n", encoding="utf-8")
runner = subprocess.Popen([sys.executable, "-c", patched, "run", "--mode", "review", "--cd", str(P), "--title", "fake", "--brief", str(brief), *PICK], env=ENV, **pipe)
dg.STATE = W / "state"; dg.LOG = dg.STATE / "log.tsv"; dg.AUTO_OFF = dg.STATE / "auto.off"
import codexview as cv  # noqa: E402
live, d = [], {}
for _ in range(150):
    live = [r for r in cv.runs() if r["state"] == "working"]
    d = cv.detail(live[0]["id"]) if live else {"steps": []}
    if len(d["steps"]) == 4 and "Reading big.txt" in see():
        break
    time.sleep(0.1)
ok("the view follows a run while Codex is still working", runner.poll() is None and d.get("state") == "working" and d["busy"] == "Running the tests")
ok("the view has the title, the goal and the checklist", live and live[0]["title"] == "fake" and d["goal"] == "say OK." and [x["status"] for x in d["plan"]] == ["in_progress", "pending"])
ok("watch shows output while Codex is still running", "Reading big.txt" in see() and runner.poll() is None and "last message" not in see())
(W / "go").touch()
r_out, r_err = runner.communicate(timeout=30)
try:
    watcher.wait(timeout=30)
except subprocess.TimeoutExpired:
    watcher.kill()
w_out = see()
ok("result is still one JSON object on stdout", runner.returncode == 0 and json.loads(r_out)["result"] == {"summary": "done"})
argv = (W / "argv").read_text()
ok("chosen model and effort reach Codex, which reports in events", "-m fake-model --effort low" in argv and "--json" in argv)
ok("log keeps model, effort and tokens", "fake-model  low  12345 tokens" in run("log")[1])
ok("run prints how to watch it", "watch " + json.loads(r_out)["id"] in r_err)
ok("watch waits for the run, shows it to the end and stops", "Waiting for" in w_out and "first message" in w_out and "last message caf\u00e9" in w_out and "Run ended" in w_out)
ok("watch hides the brief and long output, and tells how a command ended", "say OK" not in w_out and "dump" not in w_out and "ended with code 1" in w_out)
rid = json.loads(r_out)["id"]
d = cv.detail(rid)
ok("a finished run: state, summary, completed checklist, exit code", d["state"] == "done" and d["summary"] == "done" and {x["status"] for x in d["plan"]} == {"completed"} and cv.step(rid, 3)["exit"] == 1)
ok("output comes only when asked for", "dump" not in json.dumps(d) and "dump" in cv.step(rid, 2)["out"])
ok("a run notes which chat it belongs to", (W / "state" / "runs" / json.loads(r_out)["id"] / "chat").read_text() == "chat-0001-test")
replay = subprocess.run([sys.executable, "-X", "utf8", str(D), "watch", json.loads(r_out)["id"]], env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=30)
ok("a finished run can be replayed", "last message" in replay.stdout)
ok("log text cannot send terminal control codes", "\x1b" not in w_out)
killed = W / "killed"; killed.mkdir()
(killed / "live").write_text(str(time.time() + 60))
ok("a started run counts as live", dg.is_live(killed))
(killed / "live").write_text("1")
os.utime(killed / "live", (time.time() - 60,) * 2)
ok("a run without a sign of life for half a minute does not count as live", not dg.is_live(killed))
(killed / "done").touch()
ok("a slow end is not taken for a cut-off run while it gives signs of life", not dg.settling(killed) and [os.utime(killed / "live"), dg.settling(killed)][1])
(killed / "done").unlink()
ok("a run whose process was killed does not count as live", not dg.is_live(killed))
quick = subprocess.Popen([sys.executable, "-X", "utf8", str(D), "watch"], env=ENV, stdout=open(shown, "wb"))
wait_for_waiting()
brief.write_text("FAIL FAST\n", encoding="utf-8")
r = subprocess.run([sys.executable, "-c", patched, "run", "--mode", "investigate", "--cd", str(P), "--title", "fast", "--brief", str(brief), *PICK], env=ENV, capture_output=True, text=True, encoding="utf-8")
try:
    quick.wait(timeout=15)
except subprocess.TimeoutExpired:
    quick.kill()
ok("watch catches a very short run and shows its startup error", "ERROR: startup problem" in see() and "Run ended" in see())
(W / "go").unlink()
for how, args, want in (("stopped", [], 9), ("timeout", ["--timeout", "3"], 8)):  # both must also end what Codex started
    brief.write_text("Objective: wait.\n", encoding="utf-8")
    before, new = {x["id"] for x in cv.runs()}, []
    p = subprocess.Popen([sys.executable, "-c", patched, "run", "--mode", "review", "--cd", str(P), "--title", how, "--brief", str(brief), *PICK, *args], env=ENV, **pipe)
    while not new and p.poll() is None:
        time.sleep(0.1)
        new = [x["id"] for x in cv.runs() if x["id"] not in before and x["state"] == "working" and cv.detail(x["id"])["steps"]]
    if how == "stopped" and new:
        cv.stop(new[0])
    p_out, p_err = p.communicate(timeout=30)
    log = dg.STATE / "runs" / json.loads(p_out)["id"] / "events.jsonl"
    size = log.stat().st_size
    (W / "argv").unlink(missing_ok=True)
    (W / "go").touch()
    time.sleep(1)  # a survivor would now finish its work
    (W / "go").unlink()
    ok(f"a run can end early: {how}", p.returncode == want and json.loads(p_out)["status"] == how and cv.runs()[0]["state"] == ("stopped" if how == "stopped" else "failed"))
    ok(f"nothing keeps running afterwards: {how}", log.stat().st_size == size and not (W / "argv").exists())
ok("failure on stdout is still recognized after long stderr output", r.returncode == 5 and json.loads(r.stdout)["status"] == "auth")

if "--live" in sys.argv:
    listed = dg.codex_models()  # plumbing test: the last listed model is enough
    if not (listed or os.environ.get("DELEGATE_TEST_MODEL")):
        sys.exit("no Codex model list found: set DELEGATE_TEST_MODEL")
    PICK[1] = os.environ.get("DELEGATE_TEST_MODEL") or listed[-1]["model"]
    print("4. live Codex runs (uses quota)")
    (P / "notes.txt").write_text("uncommitted user work\n", encoding="utf-8")  # must survive everything below
    brief.write_text("Objective: independent review of stats.py and test_stats.py.\nContext: tiny stats helper; median() must be the "
                     "statistical median for any non-empty list of numbers.\nDeliverable: prioritized findings with file:line.\n", encoding="utf-8")
    rc, r = run("run", "--mode", "review", "--cd", str(P), "--title", "live review", "--brief", str(brief), "--timeout", "600")
    print("     ", json.dumps(r.get("result"), ensure_ascii=False)[:400] if isinstance(r, dict) else r)
    ok("review ran (exit 0, structured result)", rc == 0 and isinstance(r.get("result"), dict))
    ok("review found the even-length median bug", rc == 0 and "even" in json.dumps(r["result"]).lower())
    ok("read-only review changed no files", r.get("readonly_intact") is True)
    brief.write_text("Objective: fix median() in stats.py so even-length lists return the mean of the two middle values; "
                     "add a test for it in test_stats.py.\nPermitted files: stats.py, test_stats.py only.\n"
                     "Testing: run `python -m pytest -q` if pytest is available, else run the tests by calling the functions with python.\n", encoding="utf-8")
    rc, r = run("run", "--mode", "implement", "--cd", str(P), "--title", "live implement", "--brief", str(brief), "--timeout", "900")
    print("     ", r.get("diffstat") if isinstance(r, dict) else r)
    ok("implement ran in a worktree with a patch", rc == 0 and Path(r.get("patch", "")).is_file() and "stats.py" in r.get("diffstat", ""))
    ok("main checkout untouched by implement", (P / "stats.py").read_text() == "def median(xs):\n    s = sorted(xs)\n    return s[len(s) // 2]\n")
    ok("uncommitted user work preserved", (P / "notes.txt").read_text() == "uncommitted user work\n")
    if rc == 0:
        chk = subprocess.run(["git", "apply", "--check", r["patch"]], cwd=P, capture_output=True)
        ok("patch applies cleanly to the main checkout", chk.returncode == 0)
        exec_ns = {}
        wt_src = (Path(r["worktree"]) / "stats.py").read_text(encoding="utf-8")
        exec(wt_src, exec_ns)
        ok("independently verified: median([1,2,3,4]) == 2.5", exec_ns["median"]([1, 2, 3, 4]) == 2.5)
        run("cleanup", r["id"])
        ok("cleanup removed the worktree", not Path(r["worktree"]).exists())
    rc, r = run("run", "--mode", "investigate", "--cd", str(P), "--title", "timeout", "--brief", str(brief), "--timeout", "2")
    ok("timeout handled (exit 8, hint, no crash)", rc == 8 and r["status"] == "timeout" and "hint" in r)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
