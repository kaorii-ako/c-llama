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


def check_diff(diff, root):
    r = subprocess.run(["git", "apply", "--check", "-"], input=diff, cwd=root, capture_output=True, text=True, timeout=30)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


async def draft_patch(task, paths, root=None):
    root = root or repo_root()
    files = []
    for p in paths:
        f = resolve(root, p)
        files.append(f"=== {p} ===\n{f.read_text(errors='replace')}")
    ctx = await llama.n_ctx()
    user = "\n\n".join(files) + f"\n\nTask: {task}"
    resp = await llama.chat([{"role": "system", "content": PATCH_SYSTEM}, {"role": "user", "content": user}],
                            max_tokens=max(min(ctx // 2, 4096), 512))
    acc = {"prompt_tokens": 0, "completion_tokens": 0}
    usage_of(resp, acc)
    diff = extract_diff(content(resp))
    if not diff:
        return "No diff returned by the local model. git apply --check: not run.", acc
    ok, detail = check_diff(diff, root)
    verdict = "git apply --check: OK" if ok else f"git apply --check: FAILED\n{detail}"
    return f"{diff}\n{verdict}\nNothing was written. Review, then apply with git apply or your own edits.", acc
