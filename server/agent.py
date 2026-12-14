import json
import os
import re
import subprocess
import time

import httpx

from server import llama
from server.tools import TOOLS, resolve, run_tool

EXPLORE_SYSTEM = """You are a read-only code explorer inside a repository. Answer the question using the tools.
Work efficiently: grep or glob first, then read only the line ranges you need.
When done, reply without tool calls, in exactly this format:
Findings:
- path/to/file.ext:LINE - what is there and why it matters
Confidence: high|medium|low - one line on what you verified and what you did not.
Cite only lines you actually read. Be brief."""

ASK_SYSTEM = "Answer concisely and precisely. Keep only what matters."

PATCH_SYSTEM = """You write patches. Output ONLY a unified diff in git format (diff --git a/PATH b/PATH, --- a/PATH, +++ b/PATH, @@ hunks).
Paths are relative to the repository root. Keep enough context lines for the patch to apply. No prose, no explanation."""

TRIMMED = "[old tool result trimmed to save context]"


def repo_root():
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def usage_of(resp, acc):
    u = resp.get("usage") or {}
    acc["prompt_tokens"] += u.get("prompt_tokens", 0)
    acc["completion_tokens"] += u.get("completion_tokens", 0)


def size(messages):
    return sum(llama.tokens(str(m.get("content") or "")) + llama.tokens(json.dumps(m.get("tool_calls", ""))) for m in messages)


def trim(messages, budget):
    for m in messages:
        if size(messages) <= budget:
            return
        if m["role"] == "tool" and m["content"] != TRIMMED:
            m["content"] = TRIMMED


def content(resp):
    choice = resp["choices"][0]
    text = (choice["message"].get("content") or "").strip()
    if not text and choice.get("finish_reason") == "length":
        return "[local model hit max_tokens before answering; if it is a thinking model, unset CLLAMA_THINK or lower --reasoning-budget]"
    return text


def cut(text, max_tokens):
    room = max_tokens * 4
    return text if len(text) <= room else text[:room].rsplit("\n", 1)[0] + "\n[truncated]"


def finish(text, max_tokens, stop=None):
    text = (text or "").strip() or "No findings returned."
    lines = text.splitlines()
    conf = next((l for l in reversed(lines) if l.lower().lstrip("-* ").startswith("confidence")), None)
    if conf:
        lines.remove(conf)
    else:
        conf = "Confidence: unknown - the local model gave no confidence note."
    if stop:
        conf += f" (stopped early: {stop} cap)"
    body = "\n".join(lines).strip()
    return f"{cut(body, max(max_tokens - llama.tokens(conf) - 8, 0))}\n{conf}"


async def explore(question, paths=None, root=None):
    root = root or repo_root()
    max_iters = llama.setting("CLLAMA_MAX_ITERS", 12)
    max_report = llama.setting("CLLAMA_MAX_REPORT_TOKENS", 800)
    deadline = time.monotonic() + llama.setting("CLLAMA_TIMEOUT_S", 180.0)
    budget = int(await llama.n_ctx() * 0.7)
    hint = f"\nStart with these paths: {', '.join(paths)}" if paths else ""
    messages = [{"role": "system", "content": EXPLORE_SYSTEM}, {"role": "user", "content": question + hint}]
    acc = {"prompt_tokens": 0, "completion_tokens": 0, "iterations": 0}
    final, stop = None, None
    for _ in range(max_iters):
        left = deadline - time.monotonic()
        if left <= 1:
            stop = "time"
            break
        trim(messages, budget)
        try:
            resp = await llama.chat(messages, tools=TOOLS, max_tokens=1024, timeout=left)
        except httpx.TimeoutException:
            stop = "time"
            break
        acc["iterations"] += 1
        usage_of(resp, acc)
        msg = resp["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        if not calls:
            final = content(resp)
            break
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for call in calls:
            fn = call.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
                out = run_tool(root, fn.get("name", ""), args if isinstance(args, dict) else {})
            except json.JSONDecodeError as e:
                out = f"error: bad tool arguments: {e}"
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": out})
    else:
        stop = "iteration"
    if final is None:
        left = deadline - time.monotonic()
        if left > 1:
            messages.append({"role": "user", "content": "Budget exhausted. Stop using tools and write the final report now from what you found, in the required format."})
            trim(messages, budget)
            try:
                resp = await llama.chat(messages, max_tokens=max(max_report * 2, 1024), timeout=left)
                usage_of(resp, acc)
                final = content(resp)
            except httpx.TimeoutException:
                final = ""
        else:
            final = ""
    return finish(final, max_report, stop), acc


async def ask(prompt, context=""):
    max_report = llama.setting("CLLAMA_MAX_REPORT_TOKENS", 800)
    user = f"{context}\n\n---\n\n{prompt}" if context else prompt
    resp = await llama.chat([{"role": "system", "content": ASK_SYSTEM}, {"role": "user", "content": user}], max_tokens=max(max_report * 2, 1024))
    acc = {"prompt_tokens": 0, "completion_tokens": 0}
    usage_of(resp, acc)
    return cut(content(resp), max_report), acc


def extract_diff(text):
    fenced = re.search(r"```(?:diff|patch)?\n(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    m = re.search(r"^(diff --git |--- )", text, re.M)
    return text[m.start():].rstrip() + "\n" if m else ""


# --recount: local models write correct hunk bodies but miscount the @@ line counts.
def check_diff(diff, root):
    r = subprocess.run(["git", "apply", "--recount", "--check", "-"], input=diff, cwd=root, capture_output=True, text=True, timeout=30)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


SESSIONS = {}
MAX_SESSIONS = 20
REPAIRS = 2


def diff_paths(diff):
    return sorted({m for m in re.findall(r"^(?:---|\+\+\+) (?:[ab]/)?(\S+)", diff, re.M) if m != "/dev/null"})


async def draft_patch(task, paths=None, root=None, feedback="", patch_id=""):
    if patch_id:
        s = SESSIONS.get(patch_id)
        if s is None:
            raise ValueError(f"unknown patch_id {patch_id} (server restarted?); call draft_patch again without patch_id")
        root = s["root"]
        s["messages"].append({"role": "user", "content": f"Reviewer feedback:\n{feedback or task}\n\nReturn the full corrected unified diff against the ORIGINAL files. Diff only."})
    else:
        root = root or repo_root()
        if not paths:
            raise ValueError("paths is required for a new patch")
        files = [f"=== {p} ===\n{resolve(root, p).read_text(errors='replace')}" for p in paths]
        s = {"root": root, "messages": [{"role": "system", "content": PATCH_SYSTEM}, {"role": "user", "content": "\n\n".join(files) + f"\n\nTask: {task}"}]}
        patch_id = os.urandom(4).hex()
    max_tokens = max(min(await llama.n_ctx() // 2, 4096), 512)
    acc = {"prompt_tokens": 0, "completion_tokens": 0}
    diff, ok, detail = "", False, ""
    for attempt in range(REPAIRS + 1):
        resp = await llama.chat(s["messages"], max_tokens=max_tokens)
        usage_of(resp, acc)
        text = content(resp)
        s["messages"].append({"role": "assistant", "content": text})
        diff = extract_diff(text)
        ok, detail = check_diff(diff, root) if diff else (False, "no unified diff in the reply")
        if ok:
            break
        s["messages"].append({"role": "user", "content": f"That patch does not apply:\n{detail}\nReturn the full corrected unified diff only."})
    s["diff"] = diff if ok else None
    SESSIONS[patch_id] = s
    while len(SESSIONS) > MAX_SESSIONS:
        SESSIONS.pop(next(iter(SESSIONS)))
    head = f"patch_id: {patch_id} (attempts: {attempt + 1})"
    if not ok:
        return f"{head}\ngit apply --check: FAILED\n{detail}\n\n{diff}\nSend feedback with draft_patch(patch_id=..., feedback=...) or write the change yourself.", acc
    return (f"{head}\ngit apply --check: OK\n\n{diff}\n"
            f"Nothing written yet. Review it, then apply_patch(patch_id) or draft_patch(patch_id=..., feedback=...)."), acc


def apply_patch(patch_id):
    s = SESSIONS.get(patch_id)
    if s is None or not s.get("diff"):
        return f"No applicable patch for {patch_id}. Draft or fix it first."
    root, diff = s["root"], s["diff"]
    for p in diff_paths(diff):
        resolve(root, p)
    ok, detail = check_diff(diff, root)
    if not ok:
        return f"Patch {patch_id} no longer applies (files changed?):\n{detail}"
    r = subprocess.run(["git", "apply", "--recount", "-"], input=diff, cwd=root, capture_output=True, text=True, timeout=30)
    if r.returncode:
        return f"git apply failed:\n{r.stderr.strip()}"
    SESSIONS.pop(patch_id)
    return f"Applied {patch_id}: {', '.join(diff_paths(diff))}"
