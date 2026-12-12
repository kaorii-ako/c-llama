import time

from fastmcp import FastMCP

from server import agent, llama, usage

mcp = FastMCP("c-llama")


async def logged(name, coro):
    t = time.monotonic()
    try:
        text, acc = await coro
    except Exception as e:
        usage.log(name, 0, 0, 0, time.monotonic() - t, False)
        return f"c-llama {name} failed: {type(e).__name__}: {e}"
    usage.log(name, acc["prompt_tokens"], acc["completion_tokens"], llama.tokens(text), time.monotonic() - t, True)
    return text


@mcp.tool()
async def status() -> dict:
    """Local llama-server status: reachability, loaded model, context size, slots."""
    return await llama.status()


@mcp.tool()
async def ask(prompt: str, context: str = "") -> str:
    """One completion on the local model. Put large logs/outputs in context and the question in prompt; get back a short answer."""
    return await logged("ask", agent.ask(prompt, context))


@mcp.tool()
async def explore(question: str, paths: list[str] | None = None) -> str:
    """Read-only codebase exploration on the local model. Returns findings as file:line references plus a confidence note. Treat results as leads and verify the cited lines."""
    return await logged("explore", agent.explore(question, paths))


@mcp.tool()
async def draft_patch(task: str, paths: list[str] | None = None, feedback: str = "", patch_id: str = "") -> str:
    """Local model drafts a unified diff for task over the given files and self-repairs until git apply --check passes. Returns a patch_id. To revise, call again with patch_id and feedback (no need to resend the diff). Writes nothing."""
    return await logged("draft_patch", agent.draft_patch(task, paths, feedback=feedback, patch_id=patch_id))


@mcp.tool()
def apply_patch(patch_id: str) -> str:
    """Apply a reviewed draft_patch result to the working tree with git apply. Only call after you have read and approved the diff."""
    try:
        return agent.apply_patch(patch_id)
    except (ValueError, OSError) as e:
        return f"c-llama apply_patch refused: {e}"


def main():
    mcp.run()


if __name__ == "__main__":
    main()
