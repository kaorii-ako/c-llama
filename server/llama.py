import os
from pathlib import PurePath

import httpx

transport = None


class LlamaError(RuntimeError):
    pass


def setting(name, default):
    return type(default)(os.environ.get(name, default))


def url():
    return os.environ.get("LLAMA_URL", "http://127.0.0.1:8080").rstrip("/")


def tokens(text):
    return (len(text) + 3) // 4


def client(timeout=None):
    return httpx.AsyncClient(
        base_url=url(),
        timeout=timeout if timeout is not None else setting("CLLAMA_TIMEOUT_S", 180.0),
        transport=transport,
    )


async def status():
    out = {"url": url(), "reachable": False}
    try:
        async with client(5) as c:
            health = await c.get("/health")
            out["reachable"] = True
            out["health"] = health.json().get("status", health.status_code)
            props = await c.get("/props")
            if props.status_code == 200:
                p = props.json()
                out["model"] = os.environ.get("CLLAMA_MODEL") or PurePath(p.get("model_alias") or p.get("model_path") or "").name or None
                out["n_ctx"] = p.get("default_generation_settings", {}).get("n_ctx")
                out["total_slots"] = p.get("total_slots")
            slots = await c.get("/slots")
            if slots.status_code == 200:
                out["slots_busy"] = sum(1 for s in slots.json() if s.get("is_processing"))
            else:
                out["slots_busy"] = "unavailable (start llama-server with --slots)"
    except (httpx.HTTPError, ValueError) as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


async def n_ctx():
    try:
        async with client(5) as c:
            r = await c.get("/props")
            return int(r.json()["default_generation_settings"]["n_ctx"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return 8192


async def chat(messages, tools=None, max_tokens=1024, timeout=None):
    body = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": os.environ.get("CLLAMA_THINK") == "1"},
    }
    if os.environ.get("CLLAMA_MODEL"):
        body["model"] = os.environ["CLLAMA_MODEL"]
    if tools:
        body["tools"] = tools
    async with client(timeout) as c:
        r = await c.post("/v1/chat/completions", json=body)
    if r.status_code >= 400:
        raise LlamaError(f"llama-server {r.status_code}: {r.text[:500]}")
    return r.json()
