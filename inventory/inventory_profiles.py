#!/usr/bin/env python3
"""t_6147bcdc: инвентарь уникальных байт по профилям Hermes.

Метод карточки: unique = сумма st_size только для st_nlink==1 (жёсткие ссылки на
живой корпус не считаются освобождаемыми). apparent = сумма всех st_size (du-подобно).
Только чтение; ничего не удаляет.
"""
import json, os, sys, time

PROFILES = "/home/hermes/.hermes/profiles"
OUT = os.path.join(os.environ.get("WS", "."), "profiles-inventory.json")

CATEGORIES = ["cache/scratch", "cache", "checkpoints", "environments",
              "attachments", "durable", "logs"]

def categorize(rel):
    parts = rel.split(os.sep)
    if not parts or not parts[0]:
        return "root-files"
    top = parts[0]
    if top == "cache":
        if len(parts) > 1 and parts[1] == "scratch":
            return "cache/scratch"
        return "cache"
    for c in ("checkpoints", "environments", "attachments", "logs"):
        if top == c:
            return c
    if top.startswith("durable"):
        return "durable"
    return "other:" + top

def walk_profile(pdir):
    res = {}
    stack = [(pdir, "")]
    while stack:
        d, rel = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    r = os.path.join(rel, e.name) if rel else e.name
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append((e.path, r))
                    elif e.is_file(follow_symlinks=False):
                        cat = categorize(r)
                        a = res.setdefault(cat, {"apparent": 0, "unique": 0, "files": 0, "max_mtime": 0})
                        a["apparent"] += st.st_size
                        if st.st_nlink == 1:
                            a["unique"] += st.st_size
                        a["files"] += 1
                        a["max_mtime"] = max(a["max_mtime"], st.st_mtime)
        except OSError as ex:
            a = res.setdefault("PERM-ERR", {"apparent": 0, "unique": 0, "files": 0, "max_mtime": 0})
            print(f"  ! {d}: {ex}", file=sys.stderr)
    return res

def main():
    names = sorted(n for n in os.listdir(PROFILES)
                   if os.path.isdir(os.path.join(PROFILES, n)) and n != ".deleted")
    only = sys.argv[1:] if len(sys.argv) > 1 else names
    out = {}
    if os.path.exists(OUT):
        out = json.load(open(OUT))
    for n in only:
        t0 = time.time()
        cats = walk_profile(os.path.join(PROFILES, n))
        tot_app = sum(c["apparent"] for c in cats.values())
        tot_uni = sum(c["unique"] for c in cats.values())
        out[n] = {"categories": cats, "total_apparent": tot_app, "total_unique": tot_uni,
                  "walk_s": round(time.time() - t0, 1)}
        json.dump(out, open(OUT, "w"), ensure_ascii=False, indent=1)
        print(f"{n}: apparent={tot_app/2**30:.2f}GiB unique={tot_uni/2**30:.2f}GiB ({out[n]['walk_s']}s)")

if __name__ == "__main__":
    main()
