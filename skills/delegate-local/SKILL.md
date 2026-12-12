---
name: delegate-local
description: Use the c-llama MCP tools to push code exploration and log summarizing onto the local llama.cpp model instead of spending Claude tokens. Use before reading unfamiliar code, before wide searches, and when a large log or command output needs summarizing.
---

# Delegate to the local model

- Before reading unfamiliar code or searching wide, call `explore(question, paths)` first.
- To digest a large log, test output or diff, call `ask(prompt, context=<the text>)`.
- For a mechanical edit across known files, `draft_patch(task, paths)` can draft a diff. It never writes; apply it yourself only after reading it.
- Local reports are leads, not facts. Verify with narrow reads of the cited `file:line` ranges before acting.
- Skip delegation for files under ~150 lines (just read them) and for tasks that need deep reasoning or design judgment.
- If a tool reports llama-server offline, carry on without it.
