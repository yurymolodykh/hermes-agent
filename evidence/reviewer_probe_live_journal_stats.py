"""Reviewer: live evidence of failed/unconfirmed artifact uploads and mirror skips."""
import json
import re
from collections import Counter
from pathlib import Path

profiles = Path("/home/hermes/.hermes/profiles")
pat = re.compile(r"unconfirmed|upload-failed|skipped:telegram-subscription-exists|owner-mirror:delivered|owner-mirror:failed|no-deliverable-path"
                 r"|telegram-adapter-unavailable|no-owner-telegram-address")
counts = Counter()
samples = {}
for p in profiles.glob("*/logs/*"):
    if p.is_dir() or p.suffix not in (".log", ".jsonl"):
        continue
    if "delivery" not in p.name and "journal" not in p.name:
        continue
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        continue
    for line in text.splitlines():
        for m in pat.findall(line):
            counts[m] += 1
            samples.setdefault(m, []).append(f"{p.parent.parent.name}/{p.name}: {line[:230]}")
for k, v in counts.most_common():
    print(f"{v:5}  {k}")
    for s in samples[k][-2:]:
        print("       ", s)
