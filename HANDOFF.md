# HANDOFF

Status as of 2026-12-12: P0–P4 are done. `make check` is green (15 tests plus `claude plugin validate`). The plugin installs from the local marketplace (`c-llama@c-llama`, user scope, enabled).

The project was renamed from the prompt's "deshi" to **c-llama**. The env vars changed from `DESHI_*` to `CLLAMA_*`, and the usage log moved to `~/.c-llama/usage.jsonl`.

## How c-llama differs from prior art

1. local-vibes has one general `delegate` tool that can write files and run bash. c-llama is read-only: `explore` only reads, and `draft_patch` returns a diff that has been checked with `git apply --check` but never writes it or runs a shell.
2. claude-code-delegate-local is a multi-backend gateway (LiteLLM, Bifrost, cloud APIs, CLI jobs) with dozens of env vars. c-llama targets llama-server only and has 5 core env vars.
3. c-llama always returns a report capped in tokens, with `file:line` findings and a confidence line, so Claude can check them with narrow reads. Both others return free-form agent output.
4. Every call is logged with local tokens, report tokens and `est_saved`, and `/c-llama:stats` summarizes them. Neither of the others measures Claude-side savings.
5. The sandbox uses `Path.resolve()` and so follows symlinks. local-vibes confines paths lexically, which a symlink can escape. c-llama never manages llama-server, and the only startup cost is a 1-second health hook.

## Phases

- **P0**: done. Skeleton, `status`, `ask`, SessionStart hook, local marketplace. Ran `tools/list` and `tools/call status` over stdio against the real entrypoint.
- **P1**: done. Explore loop with the sandbox and caps on iterations, wall time and per-step tokens. When the context budget (70% of slot `n_ctx`) is exceeded, the oldest tool results are trimmed first. Live runs on a temporary `llama-server` with Qwen3.5-9B-Q4_K_M, `-np 2`, 32k context per slot:
  - This repo: 6 iterations, 14.7k local prompt tokens, a 280-token report, 44 s. The cited lines were correct.
  - A real ~170-file Python repo: 5 iterations, 46.3k local prompt tokens, a 261-token report, 33 s. Two cited lines spot-checked, both correct.
- **P2**: done. Skill, usage logging and `/c-llama:stats`. `stats` runs `server/usage.py` with plain `python3` (stdlib only, no venv).
- **P3**: done. `draft_patch` took 106 prompt tokens and produced a README patch that passed `git apply --check`. Nothing is written.
- **P4**: done with no new code. FastMCP already handles concurrent tool calls, and llama-server queues requests beyond its slots. Measured results:
  - Two `ask` calls of 800 tokens each: 32.6 s one after the other, 19.8 s concurrently (1.65x).
  - Two `ask` calls sent at once over MCP stdio both finished at 20.6 s.

## Doc vs prompt deviations

- When a SessionStart hook prints plain text, it goes to **Claude's context**, not to the user (hooks reference). The hook therefore prints `{"systemMessage": ...}`, which is shown to the user.
- `mcp` 2.x removed `mcp.server.fastmcp` (it was renamed to MCPServer). The prompt says FastMCP, so c-llama uses the standalone `fastmcp` package (v4).
- `--jinja` is on by default in current llama-server (`--help`: "default: enabled"). The README still shows it.
- The plugin docs say "commands/ … prefer skills/ for new plugins". `commands/` is kept because the prompt asks for it, and it still works.
- Repo root is `CLAUDE_PROJECT_DIR`, which Claude Code exports to stdio MCP servers, with cwd as the fallback.
- The venv lives in `${CLAUDE_PLUGIN_DATA}/venv` (via `UV_PROJECT_ENVIRONMENT`), because the docs say not to write state into `CLAUDE_PLUGIN_ROOT`.
- The entrypoint is the `c-llama` console script instead of `python -m server`, because `-m` puts the cwd on `sys.path` and a `server/` package in the user's own repo would shadow c-llama's.

## Failures, root-caused

- **Empty `ask` output with 800 completion tokens.** Qwen3.5 is a thinking model, and it spent the whole `max_tokens` on `reasoning_content` (finish_reason=length, content empty). Three changes:
  - Requests now send `chat_template_kwargs.enable_thinking=false`; `CLLAMA_THINK=1` turns thinking back on.
  - Generation gets twice the report cap, and the output is then cut to `CLLAMA_MAX_REPORT_TOKENS`.
  - An empty response with finish_reason=length now returns an explicit message.
  - Re-verified live.
- **`vk::DeviceLostError` on Vulkan1 (RTX 5060 through Vulkan, laptop)** during back-to-back load tests. This was the Tobari-built llama-server's Vulkan backend. The NVIDIA Vulkan device then disappeared from `--list-devices`, so the rest of the testing ran on the 610M iGPU. This is not a c-llama bug. A reboot probably brings the device back, and a CUDA build of llama-server is safer on the 5060.

## Distribution (2026-12-12)

- The MCP server is now declared inline in `plugin.json`, and the root `.mcp.json` has been deleted. Reason: the root `.mcp.json` was also loaded as a *project* MCP server when running Claude inside this repo, where `${CLAUDE_PLUGIN_ROOT}` is unset, so it showed CONNECTION_CLOSED. The prompt's layout is overridden here because the docs allow an inline `mcpServers`.
- Added an MIT LICENSE. Public install: `claude plugin marketplace add kaorii-ako/c-llama`, then `claude plugin install c-llama@c-llama`.

## v0.2.0: local coder loop (2026-12-12)

- **Change of design:** the user asked for subagents that code. `draft_patch` now keeps a session: it returns a `patch_id`, and a revision with `patch_id` + `feedback` sends only the feedback, never the diff again.
- **Self-repair:** up to 2 retries happen inside c-llama when `git apply --check` fails, so Claude never sees those failed tries.
- **Writing files:** the new `apply_patch(patch_id)` writes the patch. This is the only thing in c-llama that writes. It re-checks the patch, refuses any path that resolves outside the repo (symlinks included), and then runs `git apply`, which itself refuses paths outside the working area. It applies only a diff that passed the check.
- **Subagent:** the new `agents/local-coder.md` is the reviewer subagent: draft → review → feedback (max 3 rounds) → apply → run tests → reply in at most 5 lines. It inherits the session model.
- **Ceiling:** sessions live in memory (last 20). A server restart loses them, and the error says to draft again.

## Known ceilings

- Token counts are estimated as chars/4. Upgrade path: llama-server `/tokenize`, if the caps turn out to be off.
- The glob matcher uses `fnmatch`, so `*` also matches across `/`. That is looser than shell glob but fine for search.
- `walk` skips `.git`, `node_modules`, venvs, `dist`, `build` and `target`. Nothing reads `.gitignore`.
- Trimming replaces whole old tool results. It does no summarizing.
- When an explore call fails, its usage is logged with 0 tokens, because partial token counts are not carried out of the loop.

## Next

- Push to GitHub as `kaorii-ako/c-llama`. This is blocked: `gh` is not logged in.
- Try a coder model (Qwen3-Coder, 30B-A3B) on the 6800 XT desktop with `-np 4`.
