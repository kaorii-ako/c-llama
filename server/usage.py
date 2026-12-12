import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path


def log_path():
    return Path(os.environ.get("CLLAMA_HOME") or Path.home() / ".c-llama") / "usage.jsonl"


def log(tool, prompt_tokens, completion_tokens, report_tokens, duration, success):
    rec = {
        "ts": round(time.time(), 3),
        "tool": tool,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "report_tokens": report_tokens,
        "est_saved": prompt_tokens - report_tokens,
        "duration_s": round(duration, 2),
        "success": success,
    }
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError as e:
        print(f"c-llama: usage log failed: {e}", file=sys.stderr)


def load():
    p = log_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def totals(recs):
    t = defaultdict(float)
    for r in recs:
        t["calls"] += 1
        t["ok"] += bool(r.get("success"))
        for k in ("prompt_tokens", "completion_tokens", "report_tokens", "est_saved", "duration_s"):
            t[k] += r.get(k, 0)
    return t


def row(name, t):
    return f"| {name} | {int(t['calls'])} | {int(t['ok'])} | {int(t['prompt_tokens'])} | {int(t['completion_tokens'])} | {int(t['report_tokens'])} | {int(t['est_saved'])} | {t['duration_s']:.1f} |"


def summarize(recs, now=None):
    if not recs:
        return f"No c-llama usage logged yet ({log_path()})."
    now = now or time.time()
    head = "| scope | calls | ok | local prompt | local completion | report | est saved | seconds |\n|---|---|---|---|---|---|---|---|"
    out = ["## Totals", head, row("all", totals(recs)), "", "## Per tool", head]
    for tool in sorted({r.get("tool", "?") for r in recs}):
        out.append(row(tool, totals([r for r in recs if r.get("tool") == tool])))
    out += ["", "## Last 7 days", head]
    for d in range(6, -1, -1):
        day = time.strftime("%Y-%m-%d", time.localtime(now - d * 86400))
        day_recs = [r for r in recs if time.strftime("%Y-%m-%d", time.localtime(r.get("ts", 0))) == day]
        if day_recs:
            out.append(row(day, totals(day_recs)))
    return "\n".join(out)


if __name__ == "__main__":
    print(summarize(load()))
