#!/bin/sh
u="${LLAMA_URL:-http://127.0.0.1:8080}"
curl -sf -m 1 "$u/health" >/dev/null 2>&1 || printf '{"systemMessage":"c-llama offline: no llama-server at %s, delegation disabled this session"}\n' "$u"
exit 0
