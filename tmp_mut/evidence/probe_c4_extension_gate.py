"""Проба критерия 4: сужает ли _policy_artifact_payload набор до итоговых расширений.

Запуск (из дерева карточки):
    PYTHONPATH=. python3 evidence/probe_c4_extension_gate.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gateway.kanban_watchers_notifier import _policy_artifact_payload  # noqa: E402

payload = {
    "title": "Инфографика СНО",
    "artifacts": ["/tmp/report.html", "/tmp/tool.py", "/tmp/data.json", "/tmp/notes.md"],
}
out = _policy_artifact_payload("t_probe0001", "local", "local-x", payload, None)
print(json.dumps(out, ensure_ascii=False, indent=1))
