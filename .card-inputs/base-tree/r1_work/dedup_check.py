#!/usr/bin/env python3
import sqlite3, difflib, re, json

DB='/home/hermes/.hermes/upgreat-memory/memory.db'
candidates = {
 "C1": "Владелец: ингест RAG не должен копировать всю базу целиком и пересобирать её с нуля — новые документы добавляются инкрементально, простым дополнением; по умолчанию работает только retrieval, граф сущностей не пересобирается.",
 "C2": "Владелец: в трансляцию совещаний в чат не отправлять «проходные» вопросы и комментарии, не адресованные непосредственно агенту и по которым информации нет — нужен фильтр.",
 "C3": "Владелец: простые запросы не раскладывать на несколько карточек (например, не делать 3 карточки на простой запрос) — оркестратор должен трезво оценивать задачу, блокировать и снимать лишние карточки; по-настоящему сложные задачи декомпозировать.",
}

def norm(s):
    s=s.lower()
    s=re.sub(r'[^а-яa-z0-9ё ]',' ',s)
    return re.sub(r'\s+',' ',s).strip()

con=sqlite3.connect(DB)
rows=con.execute("SELECT id, canonical_text, kind, status FROM memory_items WHERE status IN ('confirmed')").fetchall()
print(f"confirmed existing: {len(rows)}\n")

for cid, cand in candidates.items():
    nc=norm(cand)
    best=None
    bestscore=0
    for rid, text, kind, st in rows:
        # token-level similarity
        a=nc.split(); b=norm(text).split()
        s=difflib.SequenceMatcher(None,a,b).ratio()
        if s>bestscore:
            bestscore=s; best=(rid,text,kind)
    print(f"=== {cid} best-match ratio={bestscore:.3f}")
    print(f"    candidate: {cand}")
    print(f"    existing : {best[1] if best else None} (kind={best[2]})" if best else "    NO existing")
    print()
