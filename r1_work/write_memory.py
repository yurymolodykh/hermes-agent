#!/usr/bin/env python3
import sys, json
sys.path.insert(0, '/home/hermes/.hermes/plugins/upgreat-memory')
from store import MemoryStore

DB = '/home/hermes/.hermes/upgreat-memory/memory.db'

# Accepted candidates: dialog sources -> source_message_id locator (session#msg)
candidates = [
    {
        "text": "Владелец: ингест RAG не должен копировать всю базу целиком и пересобирать её с нуля — новые документы добавляются инкрементально, простым дополнением; по умолчанию работает только retrieval, граф сущностей не пересобирается.",
        "kind": "working_rule",
        "session": "20261204_102114_5b999c93",
        "msg": "135330",
        "scope": "profile:01-orchestrator:global",
    },
    {
        "text": "Владелец: в трансляцию совещаний в чат не отправлять «проходные» вопросы и комментарии, не адресованные непосредственно агенту и по которым информации нет — нужен фильтр.",
        "kind": "working_rule",
        "session": "20261204_135048_5737960f",
        "msg": "136256",
        "scope": "profile:01-orchestrator:global",
    },
]

store = MemoryStore(DB)
out = {"written": [], "duplicate": []}
for c in candidates:
    prov = {
        "source_session_id": c["session"],
        "source_message_id": f"{c['session']}#{c['msg']}",
        "source_role": "system-curated",
        # 'core_import' применим только к записям с проверяемым payload source_file+sha256:
        # без него store молча исключает запись из searchable (см. _searchable_item_dicts).
        "write_origin": "operator",
    }
    try:
        rec = store.add(
            c["text"],
            kind=c["kind"],
            scope=c["scope"],
            status="confirmed",
            confidence=0.9,
            importance=0.7,
            provenance=prov,
        )
        out["written"].append({"id": rec["id"], "text": rec["canonical_text"], "kind": rec["kind"], "sid": rec["source_session_id"], "mid": rec["source_message_id"]})
    except Exception as e:
        out["duplicate"].append({"text": c["text"], "error": str(e)})

print(json.dumps(out, ensure_ascii=False, indent=2))
