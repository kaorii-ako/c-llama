import asyncio
import json
import os
import subprocess
import time

import httpx
import pytest

from server import agent, llama, tools, usage


def reply(content=None, calls=None, prompt=100, completion=10):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": msg}], "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


class FakeLlama:
    def __init__(self, script, delay=0.0, n_ctx=8192):
        self.script = list(script)
        self.delay = delay
        self.n_ctx = n_ctx
        self.requests = []

    async def __call__(self, request):
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/props":
            return httpx.Response(200, json={"model_path": "/m/qwen.gguf", "total_slots": 4, "default_generation_settings": {"n_ctx": self.n_ctx}})
        if path == "/slots":
            return httpx.Response(200, json=[{"id": 0, "is_processing": True}, {"id": 1, "is_processing": False}])
        body = json.loads(request.content)
        self.requests.append(body)
        if self.delay:
            await asyncio.sleep(self.delay)
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return httpx.Response(200, json=step(body) if callable(step) else step)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("CLLAMA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLLAMA_MODEL", raising=False)

    def install(*script, **kw):
        f = FakeLlama(script, **kw)
        monkeypatch.setattr(llama, "transport", httpx.MockTransport(f))
        return f

    yield install
    llama.transport = None


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("import os\n\ndef main():\n    return os.getcwd()\n")
    (root / "README.md").write_text("hello\n")
    (tmp_path / "secret.txt").write_text("TOKEN=hunter2\n")
    return root


def test_traversal_rejected(repo):
    for bad in ["../secret.txt", "src/../../secret.txt", "/etc/passwd", str(repo.parent / "secret.txt")]:
        with pytest.raises(tools.SandboxError):
            tools.resolve(repo, bad)
        assert tools.run_tool(repo, "read_file", {"path": bad}).startswith("error: path outside repo")
    assert tools.run_tool(repo, "list_dir", {"path": ".."}).startswith("error: path outside repo")
    assert tools.run_tool(repo, "grep", {"pattern": "TOKEN", "glob": "../*"}).startswith("error: pattern outside repo")


def test_symlink_escape_rejected(repo):
    os.symlink(repo.parent / "secret.txt", repo / "link.txt")
    os.symlink(repo.parent, repo / "up")
    os.symlink(repo / "src" / "app.py", repo / "inside.py")
    assert "outside repo" in tools.run_tool(repo, "read_file", {"path": "link.txt"})
    assert "outside repo" in tools.run_tool(repo, "read_file", {"path": "up/secret.txt"})
    assert "outside repo" in tools.run_tool(repo, "list_dir", {"path": "up"})
    assert "hunter2" not in tools.run_tool(repo, "grep", {"pattern": "TOKEN"})
    assert "link.txt" not in tools.run_tool(repo, "glob", {"pattern": "*"})
    assert "return os.getcwd()" in tools.run_tool(repo, "read_file", {"path": "inside.py"})


def test_read_tools(repo):
    assert tools.run_tool(repo, "read_file", {"path": "src/app.py", "start": 3, "end": 4}) == "3: def main():\n4:     return os.getcwd()\n[src/app.py: lines 3-4 of 4]"
    assert tools.run_tool(repo, "grep", {"pattern": r"def \w+", "glob": "*.py"}) == "src/app.py:3: def main():"
    assert tools.run_tool(repo, "glob", {"pattern": "**/*.py"}) == "src/app.py"
    assert tools.run_tool(repo, "list_dir", {}) == "README.md\nsrc/"
    assert tools.run_tool(repo, "nope", {}).startswith("error: unknown tool")


def test_report_truncation():
    long = "Findings:\n" + "\n".join(f"- src/f{i}.py:{i} - something long enough to matter here" for i in range(500)) + "\nConfidence: medium - read most files"
    out = agent.finish(long, 100)
    assert llama.tokens(out) <= 100
    assert "[truncated]" in out
    assert out.endswith("Confidence: medium - read most files")
    assert agent.finish("- a.py:1 - x", 100).endswith("no confidence note.")
    assert "(stopped early: iteration cap)" in agent.finish("x", 100, "iteration")


def test_explore_end_to_end(fake, repo):
    f = fake(
        reply(calls=[("grep", {"pattern": "def main"})]),
        reply("Findings:\n- src/app.py:3 - main entry\nConfidence: high - read it"),
    )
    report, acc = asyncio.run(agent.explore("where is main?", ["src"], root=repo))
    assert report == "Findings:\n- src/app.py:3 - main entry\nConfidence: high - read it"
    assert acc == {"prompt_tokens": 200, "completion_tokens": 20, "iterations": 2}
    tool_msg = f.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["content"] == "src/app.py:3: def main():"
    assert "Start with these paths: src" in f.requests[0]["messages"][1]["content"]


def test_iteration_cap(fake, repo, monkeypatch):
    monkeypatch.setenv("CLLAMA_MAX_ITERS", "3")
    f = fake(lambda body: reply("Findings: none\nConfidence: low - capped") if "tools" not in body else reply(calls=[("list_dir", {})]))
    report, acc = asyncio.run(agent.explore("loop forever", root=repo))
    assert acc["iterations"] == 3
    assert len(f.requests) == 4 and "tools" not in f.requests[-1]
    assert "(stopped early: iteration cap)" in report


def test_wall_time_cap(fake, repo, monkeypatch):
    monkeypatch.setenv("CLLAMA_TIMEOUT_S", "1.5")
    fake(reply(calls=[("list_dir", {})]), delay=0.4)
    t = time.monotonic()
    report, _ = asyncio.run(agent.explore("slow", root=repo))
    assert time.monotonic() - t < 2.5
    assert "time cap" in report


def test_context_trim(fake, repo):
    big = "x" * 4000
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}] + [{"role": "tool", "content": big} for _ in range(5)]
    agent.trim(msgs, 2500)
    assert [m["content"] == agent.TRIMMED for m in msgs[2:]] == [True, True, True, False, False]


def test_status_and_ask(fake):
    f = fake(reply("short answer", prompt=5000, completion=20))
    s = asyncio.run(llama.status())
    assert s == {"url": "http://127.0.0.1:8080", "reachable": True, "health": "ok", "model": "qwen.gguf", "n_ctx": 8192, "total_slots": 4, "slots_busy": 1}
    text, acc = asyncio.run(agent.ask("summarize", "log " * 1000))
    assert text == "short answer" and acc["prompt_tokens"] == 5000
    assert f.requests[0]["messages"][1]["content"].endswith("---\n\nsummarize")


def test_status_offline(monkeypatch):
    monkeypatch.setenv("LLAMA_URL", "http://127.0.0.1:9")
    s = asyncio.run(llama.status())
    assert s["reachable"] is False and "error" in s


GOOD = "```diff\ndiff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-hello\n+hello world\n```"
BAD = GOOD.replace("-hello", "-goodbye")


def patch_id(out):
    return out.split()[1]


def test_draft_patch_review_loop_and_apply(fake, repo):
    f = fake(reply(GOOD), reply(GOOD.replace("hello world", "hello there")))
    out, _ = asyncio.run(agent.draft_patch("greet", ["README.md"], root=repo))
    assert "git apply --check: OK" in out and "(attempts: 1)" in out
    assert (repo / "README.md").read_text() == "hello\n"
    pid = patch_id(out)
    out, _ = asyncio.run(agent.draft_patch("", feedback="say there, not world", patch_id=pid))
    assert "+hello there" in out and patch_id(out) == pid
    assert "say there, not world" in f.requests[1]["messages"][-1]["content"]
    assert f.requests[1]["messages"][2]["role"] == "assistant"
    assert agent.apply_patch(pid) == f"Applied {pid}: README.md"
    assert (repo / "README.md").read_text() == "hello there\n"
    assert agent.apply_patch(pid).startswith("No applicable patch")


def test_draft_patch_self_repair(fake, repo):
    f = fake(reply(BAD), reply("sorry"), reply(GOOD))
    out, acc = asyncio.run(agent.draft_patch("greet", ["README.md"], root=repo))
    assert "git apply --check: OK" in out and "(attempts: 3)" in out
    assert "does not apply" in f.requests[1]["messages"][-1]["content"]
    assert acc["prompt_tokens"] == 300
    fake(reply(BAD))
    out, _ = asyncio.run(agent.draft_patch("greet", ["README.md"], root=repo))
    assert "FAILED" in out and agent.apply_patch(patch_id(out)).startswith("No applicable patch")


def test_draft_patch_sandbox(fake, repo):
    with pytest.raises(tools.SandboxError):
        asyncio.run(agent.draft_patch("x", ["../secret.txt"], root=repo))
    with pytest.raises(ValueError):
        asyncio.run(agent.draft_patch("x", patch_id="nope"))
    agent.SESSIONS["evil"] = {"root": str(repo), "diff": "--- a/../secret.txt\n+++ b/../secret.txt\n@@ -1 +1 @@\n-TOKEN=hunter2\n+pwned\n"}
    with pytest.raises(tools.SandboxError):
        agent.apply_patch("evil")
    assert (repo.parent / "secret.txt").read_text() == "TOKEN=hunter2\n"


def test_usage_log_and_stats(fake, tmp_path):
    from server.__main__ import logged

    fake(reply("ok", prompt=3000, completion=50))
    assert asyncio.run(logged("ask", agent.ask("q", "big"))) == "ok"

    async def boom():
        raise RuntimeError("down")

    assert asyncio.run(logged("explore", boom())) == "c-llama explore failed: RuntimeError: down"
    recs = usage.load()
    assert [(r["tool"], r["prompt_tokens"], r["report_tokens"], r["est_saved"], r["success"]) for r in recs] == [("ask", 3000, 1, 2999, True), ("explore", 0, 0, 0, False)]
    text = usage.summarize(recs)
    assert "| all | 2 | 1 | 3000 | 50 | 1 | 2999 |" in text and "| explore | 1 | 0 |" in text and "## Last 7 days" in text
    out = subprocess.run(["python3", "server/usage.py"], capture_output=True, text=True, env={**os.environ}, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert "| ask | 1 | 1 | 3000 |" in out.stdout


def test_concurrent_explores(fake, repo):
    fake(reply("Findings:\n- README.md:1 - hi\nConfidence: high - read"), delay=0.5)

    async def both():
        return await asyncio.gather(*(agent.explore(f"q{i}", root=repo) for i in range(4)))

    t = time.monotonic()
    results = asyncio.run(both())
    assert time.monotonic() - t < 1.2
    assert all(r[0].startswith("Findings:") for r in results)


def test_thinking_off_and_length_starvation(fake, monkeypatch):
    starved = reply("")
    starved["choices"][0]["finish_reason"] = "length"
    f = fake(starved)
    text, _ = asyncio.run(agent.ask("q"))
    assert text.startswith("[local model hit max_tokens")
    assert f.requests[0]["chat_template_kwargs"] == {"enable_thinking": False}
    monkeypatch.setenv("CLLAMA_THINK", "1")
    asyncio.run(agent.ask("q"))
    assert f.requests[1]["chat_template_kwargs"] == {"enable_thinking": True}


def test_ask_truncated_to_report_cap(fake, monkeypatch):
    monkeypatch.setenv("CLLAMA_MAX_REPORT_TOKENS", "50")
    fake(reply("\n".join(f"line {i} with some words" for i in range(200))))
    text, _ = asyncio.run(agent.ask("q"))
    assert llama.tokens(text) <= 55 and text.endswith("[truncated]")


def test_draft_patch_miscounted_hunk_header(fake, repo):
    # local models often get the @@ counts wrong; the body is still correct
    miscounted = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n import os\n \n def main():\n+    \"\"\"Entry point.\"\"\"\n     return os.getcwd()\n"
    fake(reply(miscounted))
    out, _ = asyncio.run(agent.draft_patch("docstring", ["src/app.py"], root=repo))
    assert "git apply --check: OK" in out and "(attempts: 1)" in out
    assert agent.apply_patch(patch_id(out)).startswith("Applied")
    assert '"""Entry point."""' in (repo / "src" / "app.py").read_text()
