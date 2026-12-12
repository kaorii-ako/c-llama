# c-llama

A Claude Code plugin that hands subagent-style work to a local llama.cpp model (`llama-server`, OpenAI-compatible API) so you spend fewer Claude tokens. Claude Code's own subagents only run Anthropic models, so c-llama does the delegation through a bundled MCP server.

c-llama never starts or manages `llama-server`. You run it yourself.

## Requirements

- [uv](https://docs.astral.sh/uv/) on PATH. Python 3.12 gets fetched by uv if you don't have it.
- `llama-server` running with tool calling turned on (`--jinja`; recent builds have it on by default):

```sh
llama-server -m model.gguf --jinja -c 65536 -np 2 -ngl 99 --port 8080
```

`-np` sets the number of parallel slots, and concurrent `explore` calls run in parallel up to that number. `-c` is the total context; each slot gets `c / np`.

## Install

From GitHub (anyone):

```sh
claude plugin marketplace add kaorii-ako/c-llama
claude plugin install c-llama@c-llama
```

From a local clone (development):

```sh
git clone https://github.com/kaorii-ako/c-llama && cd c-llama
claude plugin marketplace add ./
claude plugin install c-llama@c-llama
```

The plugin installs at user scope, so it works in every project. Restart Claude Code afterwards. The first start builds a venv in the plugin data dir, which takes a few seconds. Then run `/c-llama:status` to check the connection.

## Usage tips

- Big-context MoE setups work well, e.g. `llama-server -hf <model> -ngl 99 --n-cpu-moe 24 -fa on --jinja -c 262144`. Each slot gets `c / np` tokens of context, and `status` shows the per-slot value.
- Thinking models run with thinking off by default to save time and tokens. Set `CLLAMA_THINK=1` in the environment Claude Code is launched from to turn it on.
- Check what you've saved with `/c-llama:stats`.

## Config (environment)

| Variable | Default | Meaning |
|---|---|---|
| `LLAMA_URL` | `http://127.0.0.1:8080` | llama-server base URL |
| `CLLAMA_MODEL` | unset | `model` field sent with requests (only matters for router setups) |
| `CLLAMA_MAX_ITERS` | `12` | explore tool-loop iterations |
| `CLLAMA_MAX_REPORT_TOKENS` | `800` | cap on the text returned to Claude |
| `CLLAMA_TIMEOUT_S` | `180` | wall time per call |
| `CLLAMA_THINK` | unset | `1` turns thinking on for reasoning models (off by default because thinking can use up the token budget) |
| `CLLAMA_HOME` | `~/.c-llama` | where `usage.jsonl` is written |

## Tools

- `status()`: whether the server is reachable, the loaded model, context size and slots.
- `ask(prompt, context="")`: one completion. Use it to digest big logs and outputs.
- `explore(question, paths=[])`: a read-only agent loop (`read_file`, `grep`, `glob`, `list_dir`) locked to the repo root, with symlinks resolved. It returns `file:line` findings plus a confidence note.
- `draft_patch(task, paths, feedback="", patch_id="")`: the local model writes a unified diff and retries up to 2 times on its own until `git apply --check` passes. It returns a `patch_id`. Send `patch_id` + `feedback` to get a revision without resending the diff.
- `apply_patch(patch_id)`: applies a reviewed patch with `git apply`. Paths outside the repo are refused.

### local-coder subagent

Ask Claude to "use local-coder to ...". The flow:

1. The local model writes the code.
2. The Claude subagent reviews it and sends feedback, up to 3 rounds.
3. The subagent applies the patch and runs your tests.
4. Your main conversation gets a summary of at most 5 lines.

Claude spends tokens only on reviewing, not on typing code.

Commands: `/c-llama:status` and `/c-llama:stats`. The skill `delegate-local` tells Claude when to delegate. On startup, a SessionStart hook warns you once if the server is down.

## Develop

```sh
make check   # pytest + claude plugin validate
```
