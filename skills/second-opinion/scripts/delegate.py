#!/usr/bin/env python3
"""Cross-provider delegation adapter: the primary agent (Claude Code) hands one scoped task to the
Codex CLI and gets a structured result back. Stdlib only. Policy and judgment live in the skill's own instructions.

  status [--cd DIR]                      binary, version, sign-in method, available models, switches, project policy (JSON)
  run --mode review|investigate|implement --model M --effort low|medium|high|xhigh|max --cd DIR --title T --brief FILE|-
      [--manual] [--timeout S]           model and effort are chosen per run; `status` lists the models
  view                                   serve the Codex Wing, a local page that shows every run in plain words; keep it in
                                         the background. Closes after an hour unused
  url                                    print the address of the open Codex Wing (waits a few seconds for it to start)
  watch [ID]                             the same in a terminal; without ID, the current or next run
  log [N]                                recent runs with model, effort, tokens and recorded outcomes
  outcome ID useful|partial|wasted [NOTE]  record whether a run helped (evidence for skill-evolution)
  cleanup ID                             remove an implement run's worktree
  auto on|off                            allow or stop autonomous (unrequested) delegation on this device
  path                                   print the Codex binary that would be used

Exit codes: 0 ok, 2 usage error, 3 recursion blocked, 4 blocked by policy, 5 Codex unavailable
(missing or signed out), 6 usage limit, 7 run failed, 8 timeout, 9 stopped by the user.
State: ~/.claude/state/delegation/ (override with DELEGATION_STATE_DIR, used by tests).
"""
import argparse, glob, json, os, re, shutil, signal, subprocess, sys, threading, time
from pathlib import Path

HOME = Path.home()
STATE = Path(os.environ.get("DELEGATION_STATE_DIR") or HOME / ".claude" / "state" / "delegation")
LOG = STATE / "log.tsv"
AUTO_OFF = STATE / "auto.off"
DEPTH_VAR = "AGENT_DELEGATION_DEPTH"  # set for the delegated agent; it inherits it into its shell
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".godot", ".import", "dist", "build"}
CREDENTIAL_PATTERN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}"
                    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abpr]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{35}\b")
POLICY = re.compile(r"^[\s>*-]*`?external[ -]agents`?\s*:\s*`?(off|ask|auto)\b", re.I | re.M)
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "findings", "files_changed", "tests_run", "open_questions"],
    "properties": {
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["severity", "title", "file", "line", "evidence", "recommendation", "confidence"],
            "properties": {
                "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
                "title": {"type": "string"}, "file": {"type": "string"},
                "line": {"type": ["integer", "null"]}, "evidence": {"type": "string"},
                "recommendation": {"type": "string"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}}},
        "files_changed": {"type": "array", "items": {"type": "string"}},
        "tests_run": {"type": "array", "items": {"type": "string"}},
        "open_questions": {"type": "array", "items": {"type": "string"}}}}
HEADER = """You are a delegated secondary coding agent. Claude Code is the primary agent and technical lead for this user; it will verify your work, so give evidence (file:line, commands and their output), not just conclusions.
Rules for this task:
- Do not delegate: never run codex, claude or other agent CLIs. Do not ask the user anything; put open questions in your answer.
- Do not commit, push, create branches, change git config or remotes, install packages or use the network unless the brief explicitly allows it.
- Do not open or print secrets (.env files, private keys, credentials, tokens).
- Stay inside the brief's scope and permitted files. The project's own instructions (AGENTS.md and similar) apply.
- {mode_rule}
Progress messages: the user follows your work on a page and is not reading the code. Write them in plain, everyday English, one or two short sentences, without paths or jargon.
- Before any command, send a message with one sentence on what the job is, then your plan as 3 to 6 lines, each exactly like `- [ ] step`.
- After that, send a message whenever you start a step or learn something that matters: what you are checking and why, or what you found. Begin it with the step it belongs to, such as `Step 2/5: `.
Final answer: the JSON object the output schema describes. findings = prioritized issues (empty if none); files_changed = paths you edited (empty if none); tests_run = "command -> result" lines.

--- BRIEF ---
"""
MODE_RULE = {
    "review": "Mode: independent review, read-only. Change no files. Challenge assumptions; look for bugs, edge cases, missing tests, security, performance and requirement mismatches. Rank findings by severity.",
    "investigate": "Mode: investigation, read-only. Change no files. Find the root cause or answer the question, with evidence.",
    "implement": "Mode: implementation in an isolated git worktree (your working directory). Edit only files the brief permits, keep the change minimal, and run the tests the brief names.",
}


def out(obj, code=0):
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252; results can hold any text
    print(json.dumps(obj, indent=2, ensure_ascii=False))
    sys.exit(code)


def fail(code, error, msg, **extra):
    out({"status": "blocked" if code in (3, 4) else "error", "error": error, "message": msg, **extra}, code)


def sh(cmd, cwd=None, timeout=60, **kw):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired):
        return None


def version_key(binary):
    r = sh([binary, "--version"], timeout=20)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)(\S*)", r.stdout if r else "")
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1) if m else None  # a pre-release sorts below its release


def candidates():
    c = shutil.which("codex")
    if c:
        yield c
    if os.name == "nt":  # the Codex desktop app ships the newest CLI; its folder name changes with each update
        r = sh(["powershell", "-NoProfile", "-Command", "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"], timeout=30)
        for loc in (r.stdout.splitlines() if r and r.returncode == 0 else []):
            yield os.path.join(loc.strip(), "app", "resources", "codex.exe")
    yield "/Applications/Codex.app/Contents/Resources/codex"
    yield "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"  # Codex inside the ChatGPT app on macOS
    for ed in (".vscode", ".cursor"):  # bundled with the OpenAI extension for VS Code / Cursor
        yield from glob.glob(str(HOME / ed / "extensions" / "openai.chatgpt-*" / "bin" / "*" / "codex*"))


def resolve():
    """Newest working Codex CLI among PATH, desktop app and editor extensions: (path, version) or (None, None)."""
    best = (None, None)
    for c in dict.fromkeys(candidates()):
        if os.path.isfile(c) and (k := version_key(c)) and (best[1] is None or k > best[1]):
            best = (c, k)
    return best


def sign_in(binary):
    """Sign-in method only; never reads or prints the token store."""
    r = sh([binary, "login", "status"], timeout=30)
    t = ((r.stdout + r.stderr) if r else "").lower()
    if "chatgpt" in t and "logged in" in t:
        return "chatgpt"
    if "api key" in t and "logged in" in t:
        return "api-key"
    return "none" if "not logged in" in t else "unknown"


def codex_models():
    """Models this account can pick now, best first, from the list Codex itself keeps; [] if it is missing or changed."""
    f = Path(os.environ.get("CODEX_HOME") or HOME / ".codex") / "models_cache.json"
    try:
        return [{"model": m["slug"], "description": m.get("description", "")}
                for m in json.loads(f.read_text(encoding="utf-8"))["models"] if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def project_policy(d):
    """'external-agents: off|ask|auto' in the project's AGENTS.md or CLAUDE.md, nearest first, up to the repo root."""
    p = Path(d).resolve()
    for q in [p, *p.parents]:
        if q == HOME:
            break
        for name in ("AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md"):
            f = q / name
            if f.is_file() and (m := POLICY.search(f.read_text(encoding="utf-8", errors="ignore"))):
                return m[1].lower(), str(f)
        if (q / ".git").exists():
            break
    return "auto", None


def fingerprint(root, limit=200_000):
    fp = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fns:
            p = os.path.join(dp, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            fp[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns)
            if len(fp) > limit:
                return None
    return fp


NOISE = re.compile(r"rmcp|mcp_startup|mcp server|failed to load skill", re.I)


def classify(text):
    lines = [l for l in text.splitlines() if not NOISE.search(l)]
    t = "\n".join(lines[-80:]).lower()
    for code, kind, pat in [
        (6, "usage-limit", r"usage limit|rate.?limit|\b429\b|quota|too many requests|limit reached|try again (in|at)"),
        (5, "auth", r"not logged in|unauthori[sz]ed|\b401\b|login required|log ?in again|refresh token|token (has )?expired"),
        (7, "model-unsupported", r"model .*not supported|not supported when using codex|unknown model|model .*not found"),
        (7, "network", r"error sending request|connection (refused|reset|closed)|dns|network|stream disconnected|timed out"),
    ]:
        if re.search(pat, t):
            return code, kind
    return 7, "failed"


HINTS = {
    "usage-limit": "Codex usage limit reached. Do not retry now; continue without Codex and say so only if it affects the result.",
    "auth": "Codex is signed out. The user signs in with `codex login` in their own terminal (ChatGPT sign-in); never handle credentials.",
    "model-unsupported": "The selected Codex binary rejects this model. Pick one that `delegate.py status` lists; the desktop app's CLI is usually newest.",
    "network": "Network problem reaching OpenAI. One retry later at most; otherwise continue without Codex.",
    "failed": "Codex failed. Read codex.log in the run dir once; do not loop on retries.",
    "stopped": "The user stopped this run on the Codex Wing. Do not start it again unless they ask; continue without Codex.",
    "timeout": "Codex exceeded the timeout. Narrow the brief or raise --timeout; do not rerun the same brief unchanged.",
}


def tokens_used(events):
    """Tokens that count toward the plan (cached input does not), or None when Codex did not report them."""
    total = None
    for line in events.split("\n"):  # not splitlines: text inside an event can hold other line signs
        try:
            e = json.loads(line.partition("\t")[2])
            u = e["usage"] if e["type"] == "turn.completed" else None
            total = (total or 0) + u["input_tokens"] - u.get("cached_input_tokens", 0) + u["output_tokens"] if u else total
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return total


def failure_text(events):
    """Only what Codex reports as an error: a file it read can also hold words such as "rate limit"."""
    out = []
    for line in events.split("\n"):  # not splitlines: text inside an event can hold other line signs
        raw = line.partition("\t")[2]
        try:
            e = json.loads(raw)
            out += [json.dumps(e)] if e.get("type") in ("error", "turn.failed") else []
        except (ValueError, AttributeError):
            out.append(raw)
    return "\n".join(out)


def end_process(p):
    """Ends Codex and everything it started; False if something may have survived."""
    if os.name == "nt":
        r = sh([os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe"), "/PID", str(p.pid), "/T", "/F"])
        clean = bool(r) and r.returncode == 0
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
            clean = True
        except OSError:
            clean = False
    if p.poll() is None:
        p.kill()
    p.wait()
    return clean


def git(cwd, *args):
    return sh(["git", "-C", str(cwd), *args], timeout=120)


def append_log(*fields):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in fields) + "\n")


def prune(keep=30):
    runs = sorted(p for p in (STATE / "runs").glob("*") if p.is_dir())
    for p in runs[:-keep]:
        if not (p / "wt").exists():  # never drop a run whose worktree still holds unreviewed work
            shutil.rmtree(p, ignore_errors=True)


def cmd_run(a):
    depth = int(os.environ.get(DEPTH_VAR) or 0)
    if depth >= 1:
        fail(3, "recursion", "This process is already a delegated agent; delegation is one level deep only.")
    cd = Path(a.cd).resolve()
    if not cd.is_dir():
        fail(2, "usage", f"--cd is not a directory: {cd}")
    brief = sys.stdin.read() if a.brief == "-" else Path(a.brief).read_text(encoding="utf-8")
    if not brief.strip():
        fail(2, "usage", "Empty brief.")
    if len(brief) > 40_000:
        fail(2, "usage", "Brief over 40,000 characters: send a summary and file paths, not file contents or transcripts.")
    a.image = [Path(i).resolve() for i in (a.image or [])]
    missing = [str(i) for i in a.image if not i.is_file()]
    if missing:
        fail(2, "usage", f"--image file not found: {', '.join(missing)}")
    if CREDENTIAL_PATTERN.search(brief):
        fail(4, "secret-in-brief", "The brief looks like it contains a credential. Remove it; never send secrets.")
    policy, src = project_policy(cd)
    if policy == "off":
        fail(4, "disabled-for-project", f"External agents are off for this project ({src}).")
    if not a.manual and policy == "ask":
        fail(4, "needs-user-request", f"This project allows external agents only when the user asks ({src}). Use --manual only after the user asked for this task.")
    if not a.manual and AUTO_OFF.exists():
        fail(4, "auto-off", "Autonomous delegation is off on this device (delegate.py auto on). Use --manual only when the user asked.")
    binary, _ = resolve()
    if not binary:
        fail(5, "not-installed", "Codex CLI not found (PATH, Codex desktop app, VS Code/Cursor extension).")
    auth = sign_in(binary)
    if auth in ("none", "unknown"):
        fail(5, "auth", HINTS["auth"], sign_in=auth)
    if auth == "api-key" and not a.allow_api_billing:
        fail(4, "api-billing", "Codex is signed in with an API key (separately billed). Needs the user's explicit approval: --allow-api-billing.")

    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + a.mode[:3]
    rd = STATE / "runs" / rid
    rd.mkdir(parents=True)
    top = git(cd, "rev-parse", "--show-toplevel")
    top = Path(top.stdout.strip()) if top and top.returncode == 0 else None
    work, wt = cd, None
    if a.mode == "implement":
        if not top:
            fail(2, "usage", "implement needs a git repository: the work runs in an isolated worktree.")
        wt = rd / "wt"
        r = git(top, "worktree", "add", "--detach", str(wt), "HEAD")
        if not r or r.returncode:
            fail(7, "worktree", (r.stderr if r else "git failed").strip())
        work = wt / cd.relative_to(top)
    (rd / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    prompt = HEADER.format(mode_rule=MODE_RULE[a.mode]) + brief
    (rd / "brief.md").write_bytes(prompt.encode("utf-8"))
    cmd = [binary, "exec", "-m", a.model, "--effort", a.effort, "-s", "workspace-write" if wt else "read-only", "-C", str(work), "--ephemeral",
           "--json", "--reasoning-summary", "auto", "--output-schema", str(rd / "schema.json"), "-o", str(rd / "result.json")]
    if not top:
        cmd.append("--skip-git-repo-check")
    for img in a.image or []:  # codex exec -i: the model receives the image itself, not just a path
        cmd += ["-i", str(img)]
    cmd.append("-")  # prompt via stdin: no shell, no quoting
    before = None if wt else fingerprint(work)
    env = dict(os.environ, **{DEPTH_VAR: str(depth + 1)})
    t0 = time.time()
    (rd / "meta.json").write_text(json.dumps({"id": rid, "title": a.title, "mode": a.mode, "model": a.model, "effort": a.effort, "project": (top or cd).name,
                                              "started": t0, "timeout": a.timeout, "images": len(a.image)}), encoding="utf-8")
    if os.environ.get("CLAUDE_CODE_SESSION_ID"):
        (rd / "chat").write_text(os.environ["CLAUDE_CODE_SESSION_ID"], encoding="utf-8")  # whose job it is, for the Agent Office and the Codex Wing
    # `live` holds the latest possible end and is touched every second until the result is out, so a killed process is
    # noticed. `done` says that Codex has ended: deleting `live` instead could fail on Windows while a watcher reads it, and lose the result.
    (rd / "live").write_text(str(t0 + a.timeout + 60), encoding="utf-8")
    print(f'Watch this run live: python "{Path(__file__).resolve()}" watch {rid}', file=sys.stderr, flush=True)

    def record(pipe):  # each event with the moment it came, for the Codex Wing
        with open(rd / "events.jsonl", "wb") as f:
            for line in pipe:
                f.write(f"{time.time():.2f}\t".encode() + line.rstrip(b"\r\n") + b"\n")
                f.flush()
    out_of_it = threading.Event()

    def heartbeat():
        while not out_of_it.wait(1):
            try:
                os.utime(rd / "live")
            except OSError:
                pass  # a watcher may be reading it
    threading.Thread(target=heartbeat, daemon=True).start()
    p, cut, warning, deadline = None, None, None, time.monotonic() + a.timeout
    try:
        with open(rd / "codex.log", "wb") as log, open(rd / "brief.md", "rb") as said:
            p = subprocess.Popen(cmd, stdin=said, stdout=subprocess.PIPE, stderr=log, env=env, start_new_session=os.name != "nt")
            recorder = threading.Thread(target=record, args=(p.stdout,), daemon=True)
            recorder.start()
            while p.poll() is None and not cut:
                try:
                    p.wait(min(1, max(0.05, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    if p.poll() is None:  # a run that ended by itself counts as finished, also right after a stop
                        cut = "stopped" if (rd / "stop").exists() else "timeout" if time.monotonic() >= deadline else None
    finally:
        if p and p.poll() is None and not end_process(p):
            warning = "Codex was ended, but something it started may still be running."
        (rd / "done").touch()
        if p:
            recorder.join(10)
            if recorder.is_alive():
                warning = "Something Codex started is still running, so the record of this run may be incomplete."
    rc = None if cut else p.returncode
    secs = round(time.time() - t0)
    events = (rd / "events.jsonl").read_text(encoding="utf-8", errors="replace")
    logtext = (rd / "codex.log").read_text(encoding="utf-8", errors="replace")

    res = {"id": rid, "mode": a.mode, "title": a.title, "model": a.model, "effort": a.effort, "seconds": secs, "run_dir": str(rd), "sign_in": auth}
    raw = (rd / "result.json").read_text(encoding="utf-8", errors="replace") if (rd / "result.json").exists() else ""
    try:
        res["result"] = json.loads(raw)
    except ValueError:
        res["result"] = raw[:8000] or None
    tokens = res["tokens"] = tokens_used(events)
    if cut:
        code, kind = (9 if cut == "stopped" else 8), cut
    elif rc != 0 or not raw:
        code, kind = classify(logtext + "\n" + failure_text(events))
    else:
        code, kind = 0, None
    if before is not None:
        after = fingerprint(work)
        res["readonly_intact"] = None if after is None else before == after
        if res["readonly_intact"] is False:
            res["changed_files"] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))[:50]
    if wt:
        git(wt, "add", "-A")  # our own throwaway worktree: stage everything so new files show in the patch
        patch = git(wt, "diff", "--cached", "--binary", "HEAD")
        (rd / "changes.patch").write_text(patch.stdout if patch else "", encoding="utf-8")
        stat = git(wt, "diff", "--cached", "--stat", "HEAD")
        res.update(worktree=str(wt), patch=str(rd / "changes.patch"), diffstat=(stat.stdout.strip() if stat else ""),
                   note="Review the patch, re-run the checks yourself, then apply with `git apply <patch>` in the target; cleanup ID afterwards.")
    res["status"] = "ok" if code == 0 else kind
    if warning:
        res["warning"] = warning
    if kind:
        res["hint"] = HINTS[kind]
    (rd / "end.tmp").write_text(json.dumps({k: res.get(k) for k in ("status", "seconds", "tokens", "readonly_intact", "warning")}), encoding="utf-8")
    os.replace(rd / "end.tmp", rd / "end.json")
    out_of_it.set()
    append_log(rid, time.strftime("%Y-%m-%d %H:%M"), a.mode, (top or cd).name, res["status"], secs, a.title,
               a.model, a.effort, f"{tokens} tokens" if tokens else "tokens unknown")
    prune()
    out(res, code)


def run_dir(rid):
    """The folder of a run, only for a real run ID."""
    rd = STATE / "runs" / rid
    return rd if re.fullmatch(r"\d{8}-\d{6}-[a-z]{3}", rid) and rd.is_dir() else None


def is_live(rd):
    try:
        return not (rd / "done").exists() and time.time() < float((rd / "live").read_text(encoding="utf-8")) and time.time() - (rd / "live").stat().st_mtime < 30
    except (OSError, ValueError):
        return False


def settling(rd):
    """Codex has ended, and its result is still being put together."""
    try:
        return not (rd / "end.json").exists() and (rd / "done").exists() and time.time() - (rd / "live").stat().st_mtime < 30
    except OSError:
        return False


def cmd_watch(a):
    sys.stdout.reconfigure(errors="replace")
    runs = STATE / "runs"
    if a.id:
        rd = run_dir(a.id)
        if not rd:
            sys.exit(f"no run {a.id}")
    else:
        rd, waiting, before = None, False, set(runs.glob("*"))
        while not rd:  # also takes a run that started and ended between two looks
            rd = max((p for p in runs.glob("*") if is_live(p) or settling(p) or (p not in before and (p / "done").exists())), default=None)
            if not rd:
                waiting or print("Waiting for the next Codex run. Ctrl+C stops watching.", flush=True)
                waiting = True
                time.sleep(0.5)
    print(f"Codex run {rd.name}. Ctrl+C stops watching, not the run.", flush=True)
    import codexview  # here, because it also imports this file
    codexview.watch(rd)


def read_log():
    rows, outcomes = [], {}
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            f = line.split("\t")
            if f[0] == "outcome" and len(f) >= 3:
                outcomes[f[1]] = " ".join(f[2:4]).strip()
            elif len(f) >= 7:
                rows.append(f)
    return rows, outcomes


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status"); s.add_argument("--cd", default=".")
    r = sub.add_parser("run")
    r.add_argument("--mode", required=True, choices=MODE_RULE)
    r.add_argument("--model", required=True, help="a model that `status` lists")
    r.add_argument("--effort", required=True, choices=["low", "medium", "high", "xhigh", "max"])  # not ultra: it delegates further
    r.add_argument("--cd", required=True)
    r.add_argument("--title", required=True, help="short label for the log, no secrets")
    r.add_argument("--brief", required=True, help="file with the task brief, or - for stdin")
    r.add_argument("--manual", action="store_true", help="the user explicitly asked for this delegation")
    r.add_argument("--allow-api-billing", action="store_true", help="only with the user's explicit approval")
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--image", action="append", help="attach an image (repeatable): screenshots/renders for visual review; never sensitive captures")
    w = sub.add_parser("watch"); w.add_argument("id", nargs="?")
    l = sub.add_parser("log"); l.add_argument("n", nargs="?", type=int, default=10)
    o = sub.add_parser("outcome"); o.add_argument("id"); o.add_argument("verdict", choices=["useful", "partial", "wasted"]); o.add_argument("note", nargs="?", default="")
    c = sub.add_parser("cleanup"); c.add_argument("id")
    au = sub.add_parser("auto"); au.add_argument("state", choices=["on", "off"])
    for name in ("view", "url", "path"):
        sub.add_parser(name)
    a = ap.parse_args()

    if a.cmd == "run":
        cmd_run(a)
    elif a.cmd == "watch":
        try:
            cmd_watch(a)
        except KeyboardInterrupt:
            pass
    elif a.cmd in ("view", "url"):
        import codexview
        codexview.serve() if a.cmd == "view" else codexview.url()
    elif a.cmd == "path":
        b, _ = resolve()
        print(b) if b else sys.exit(5)
    elif a.cmd == "status":
        b, v = resolve()
        rows, _ = read_log()
        policy, src = project_policy(a.cd)
        out({"codex": b or "not found", "version": ".".join(map(str, v[:3])) if v else None,
             "sign_in": sign_in(b) if b else None, "models": codex_models(), "autonomous": "off" if AUTO_OFF.exists() else "on",
             "project_policy": policy, "policy_source": src, "inside_delegated_agent": bool(int(os.environ.get(DEPTH_VAR) or 0)),
             "last_run": "\t".join(rows[-1]) if rows else None,
             "usage_remaining": "not reported by the CLI; a run fails with status usage-limit when exhausted"})
    elif a.cmd == "log":
        rows, outcomes = read_log()
        for f in rows[-a.n:]:
            print("  ".join(f) + (f"  [{outcomes[f[0]]}]" if f[0] in outcomes else ""))
        rows or print("no delegated runs yet")
    elif a.cmd == "outcome":
        append_log("outcome", a.id, a.verdict, a.note)
        print(f"recorded {a.verdict} for {a.id}")
    elif a.cmd == "cleanup":
        rd = STATE / "runs" / a.id
        wt = rd / "wt"
        if wt.exists():
            top = git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir")
            r = git(Path(top.stdout.strip()).parent if top and top.returncode == 0 else wt, "worktree", "remove", "--force", str(wt))
            if not r or r.returncode:
                fail(7, "cleanup", (r.stderr if r else "git failed").strip())
        print(f"cleaned {a.id}" if rd.exists() else f"no run {a.id}")
    elif a.cmd == "auto":
        STATE.mkdir(parents=True, exist_ok=True)
        AUTO_OFF.touch() if a.state == "off" else AUTO_OFF.unlink(missing_ok=True)
        print(f"Autonomous Codex delegation {a.state.upper()} on this device. Explicit requests still work.")


if __name__ == "__main__":
    main()
