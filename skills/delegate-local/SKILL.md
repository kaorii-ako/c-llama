---
name: delegate-local
description: Use the c-llama MCP tools to push code exploration and log summarizing onto the local llama.cpp model instead of spending Claude tokens. Use before reading unfamiliar code, before wide searches, and when a large log or command output needs summarizing.
---

# Delegate to the local model

- Before reading unfamiliar code or searching wide, call `explore(question, paths)` first.
- To digest a large log, test output or diff, call `ask(prompt, context=<the text>)`.
- For a well-scoped coding task, spawn the `local-coder` subagent. The local model writes the patch, the subagent reviews it, sends feedback, applies it and runs the tests, and you get back a short summary.
- To drive it yourself: `draft_patch(task, paths)` returns a checked diff and a `patch_id`. Revise with `draft_patch(patch_id=..., feedback=...)` and apply with `apply_patch(patch_id)` once you've read it.
- Local reports are leads, not facts. Verify with narrow reads of the cited `file:line` ranges before acting.
- Skip delegation for files under ~150 lines (just read them) and for tasks that need deep reasoning or design judgment.
- If a tool reports llama-server offline, carry on without it.
