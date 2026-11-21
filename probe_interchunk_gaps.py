"""Measure the two silences the stale-stream watchdog actually sees, on the live provider.

The watchdog window is "no chunks received", which covers both time-to-first-token (prefill) and
the gaps BETWEEN chunks. The ticket asks for a measured justification of the threshold, so this
probe streams requests against https://llm.letovo.site/openai (deepseek-v4-flash) — a small one and
ones shaped like the incident (~70k and ~120k tokens of context) — and reports ttft, inter-chunk
gap percentiles and the whole call duration.

No user data leaves the host: the large contexts are generated filler, and no content is printed.

Usage: python probe_interchunk_gaps.py [--sizes 70000,120000] [--rounds 2]
Key: $LETOVO_LLM_API_KEY, else the first card key in ~/.hermes/kanban-keypool.json.
"""
import argparse
import json
import os
import statistics
import sys
import time

import httpx

BASE = "https://llm.letovo.site/openai/chat/completions"
MODEL = "deepseek-v4-flash"


def api_key() -> str:
    key = os.environ.get("LETOVO_LLM_API_KEY")
    if key:
        return key
    path = os.path.expanduser("~/.hermes/kanban-keypool.json")
    with open(path, encoding="utf-8") as fh:
        pool = json.load(fh)
    for entry in pool.get("keys") or []:
        if entry.get("id") == 8 or entry.get("excluded_from_cards"):
            continue
        value = entry.get("api_key") or entry.get("key")
        if value:
            return value
    raise SystemExit("no key found")


def filler(tokens: int) -> str:
    """~12 tokens per sentence of neutral prose: the shape matters, not the meaning."""
    sentence = "Данные наблюдений передаются в журнал с указанием времени и источника события. "
    return sentence * max(1, tokens // 12)


def probe(label: str, messages, key: str, want_tokens: int = 400) -> dict:
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": True,
        "max_tokens": want_tokens,
        "temperature": 0.2,
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    stamps = []
    started = time.monotonic()
    with httpx.Client(timeout=httpx.Timeout(1800.0, connect=30.0)) as client:
        with client.stream("POST", BASE, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", "replace")[:400]
                raise SystemExit(f"{label}: HTTP {resp.status_code}: {body}")
            for _line in resp.iter_lines():
                stamps.append(time.monotonic())
    total = time.monotonic() - started
    if not stamps:
        raise SystemExit(f"{label}: no chunks received")
    ttft = stamps[0] - started
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    row = {
        "label": label,
        "chunks": len(stamps),
        "ttft_s": round(ttft, 2),
        "gap_p50_s": round(statistics.median(gaps), 3) if gaps else None,
        "gap_p95_s": round(sorted(gaps)[int(len(gaps) * 0.95)], 3) if gaps else None,
        "gap_max_s": round(max(gaps), 2) if gaps else None,
        "total_s": round(total, 2),
    }
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="70000,120000")
    ap.add_argument("--rounds", type=int, default=2)
    args = ap.parse_args()
    key = api_key()
    results = []
    small = [{"role": "user", "content": "Ответь одной фразой: что проверяет журнал наблюдений?"}]
    for _ in range(args.rounds):
        results.append(probe("small", small, key))
    for size in [int(s) for s in args.sizes.split(",") if s.strip()]:
        ctx = [
            {"role": "system", "content": filler(size)},
            {"role": "user", "content": "Перечисли три способа проверки журнала приёмки."},
        ]
        for _ in range(args.rounds):
            results.append(probe(f"large~{size}tok", ctx, key))
    worst_ttft = max(r["ttft_s"] for r in results)
    worst_gap = max(r["gap_max_s"] or 0.0 for r in results)
    print(json.dumps({
        "summary": {
            "runs": len(results),
            "worst_ttft_s": worst_ttft,
            "worst_interchunk_gap_s": worst_gap,
            "needs_more_than_240s": bool(worst_ttft > 240 or worst_gap > 240),
        }
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
