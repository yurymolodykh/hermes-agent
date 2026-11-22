import re, pathlib, sys, glob
root = pathlib.Path(sys.argv[1])
files = [p for p in sorted(root.glob("locales/*.yaml")) if not p.name.endswith(".tui.yaml")]
have = [p.name for p in files if re.search(r"^\s+owner_unavailable:", p.read_text(encoding="utf-8"), re.M)]
print(f"locales without .tui: {len(files)}; carrying owner_unavailable: {len(have)}")
missing = sorted(set(p.name for p in files) - set(have))
print("missing:", missing)
for name in ("ru", "en"):
    t = (root / f"locales/{name}.yaml").read_text(encoding="utf-8")
    m = re.search(r"owner_unavailable:\s*\"(.*?)\"\s*\n", t, re.S)
    body = m.group(1).lower() if m else "<NOT FOUND>"
    print(f"\n--- {name} ({len(body)} chars) ---\n{body}")
    for w in ("диск", "disk", "переполн", "full", "другой программ", "another program"):
        print(f"    {w!r:20} -> {w in body}")
