#!/usr/bin/env python3
"""Gate-стадия кандидата штатным валидатором (требование владельца 22.12, п.2).

Запускается на t480s (там лежит штатный валидатор skill-validator). Для каждого
run-каталога навыка:
  * gate.py <skills_dir/<id>>            — вердикт исходника (errors0, warnings0)
  * gate.py <tmpdir с одним candidate_SKILL.md> — вердикт кандидата (errors1, warnings1)
  * Если у кандидата появились новые ошибки (errors1 > errors0) или выросло
    число предупреждений (warnings1 > warnings0) — candidate отклоняется
    алгоритмически ДО очереди ревью; иначе gate-стадия пройдена.

Обновляет в run-каталоге report.json: gate_status = passed|rejected,
gate_detail = {..., verdict*}. ЕСЛИ gate-стадия отклоняет кандидата, а базовая
holdout-метрика его приняла — итоговый вердикт переставляется на "отклонён".

Использование:
  gate_stage.py <run_dir> <original_skill_dir> [--validator <.../skill-validator/gate.py>]
    run_dir             — каталог с report.json и candidate_SKILL.md
    original_skill_dir  — каталог исходного навыка (для вердикта исходника)

Для пакетной стадии по пилотной группе:
  gate_stage.py --library runs_dir --map <orig_skills_dir> [--ids ... | --all]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile


def _norm_key(results) -> list[str]:
    """Нормализованный ключ результата валидатора: (level, category, message)."""
    keys = []
    for r in results or []:
        lvl = r.get("level")
        if lvl not in ("error", "warning"):
            continue
        keys.append((lvl, r.get("category"), (r.get("message") or "").strip()))
    return keys


def run_gate(gate_py: str, path: str) -> dict:
    fd, outfile = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        proc = subprocess.run([sys.executable, gate_py, path, "--out", outfile],
                              capture_output=True, text=True, timeout=1800)
        data = {}
        if os.path.exists(outfile) and os.path.getsize(outfile) > 0:
            try:
                data = json.load(open(outfile, encoding="utf-8"))
            except json.JSONDecodeError as exc:
                return {"launch_error": f"json parse: {exc}",
                        "effective_errors": None, "warnings": None, "verdict": "LAUNCH_ERROR"}
    finally:
        if os.path.exists(outfile):
            os.remove(outfile)
    if proc.returncode not in (0, 1, 2):
        return {"launch_error": f"rc={proc.returncode}", "stderr": proc.stderr[-500:],
                "effective_errors": None, "warnings": None, "verdict": "LAUNCH_ERROR"}
    # суммарные числа по всем навыкам в проверенной цели
    skills = data.get("skills", [data])
    return {
        "verdict": data.get("verdict"),
        "check_rc": data.get("check_rc"),
        "skills_count": data.get("skills_count"),
        "effective_errors": data.get("effective_errors"),
        "warnings": data.get("warnings"),
        "keys": sorted(_norm_key(data.get("skills", [data]))),
    }


def stage_one(run_dir: str, orig_skill_dir: str, gate_py: str,
              out_report: str | None = None) -> dict:
    report_path = os.path.join(run_dir, "report.json")
    cand_file = os.path.join(run_dir, "candidate_SKILL.md")
    if not os.path.exists(cand_file):
        raise FileNotFoundError(f"нет {cand_file}")
    if not os.path.exists(report_path):
        raise FileNotFoundError(f"нет {report_path}")

    base = run_gate(gate_py, orig_skill_dir)
    # кандидат проверяем в изолированном каталоге, повторяя имя исходного навыка
    # (валидатор проверяет структуру каталога навыка, а не голый SKILL.md в корне)
    with tempfile.TemporaryDirectory() as tmp:
        cand_dir = os.path.join(tmp, os.path.basename(orig_skill_dir.rstrip("/")))
        os.makedirs(cand_dir)
        shutil.copy(cand_file, os.path.join(cand_dir, "SKILL.md"))
        cand = run_gate(gate_py, cand_dir)

    e0, e1 = base.get("effective_errors"), cand.get("effective_errors")
    w0, w1 = base.get("warnings"), cand.get("warnings")
    base_keys = set(base.get("keys") or [])
    cand_keys = set(cand.get("keys") or [])
    new_errors = cand_keys - base_keys if (e0 is not None and e1 is not None) else None
    new_warnings = cand_keys - base_keys if (w0 is not None and w1 is not None) else None
    rejected_by_errors = (e0 is not None and e1 is not None) and (e1 > e0)
    rejected_by_warnings = (w0 is not None and w1 is not None) and (w1 > w0)
    status = "passed"
    if (e0 is None or e1 is None):
        status = "undetermined"
    elif rejected_by_errors or rejected_by_warnings:
        status = "rejected"

    detail = {
        "base": {"effective_errors": e0, "warnings": w0, "verdict": base.get("verdict"),
                 "rc": base.get("check_rc")},
        "candidate": {"effective_errors": e1, "warnings": w1, "verdict": cand.get("verdict"),
                      "rc": cand.get("check_rc")},
        "new_errors": sorted(new_errors or []),
        "new_warnings": sorted(new_warnings or []),
        "status": status,
        "rule": "отклоняется, если у кандидата появились новые ошибки (e1>e0) "
                "или выросло число предупреждений (w1>w0)",
    }

    report = json.load(open(report_path, encoding="utf-8"))
    report["gate_status"] = status
    report["gate_detail"] = detail
    if status == "rejected" and report.get("verdict") == "принят":
        report["verdict"] = "отклонён"
        report["verdict_reason"] = (report.get("verdict_reason", "")
                                    + "; gate: кандидат отклонён валидатором (новые ошибки/предупреждения)")
    out = out_report or report_path
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    return detail


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("orig_skill_dir", nargs="?")
    ap.add_argument("--mapper", help="каталог, где лежат исходные навыки; id → id_dir")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--validator", default=os.path.join(
        "/home/hermes/.hermes/shared-bin/skill-validator", "gate.py"))
    a = ap.parse_args()

    gate_py = a.validator
    if not os.path.exists(gate_py):
        print(f"LAUNCH_ERROR: нет валидатора {gate_py}")
        return 3

    jobs = []
    if a.mapper:
        for sid in (a.ids or []):
            # id = "top__name"; каталог = <mapper>/<top>/<name>
            top, _, name = sid.rpartition("__")
            jobs.append((os.path.join(a.run_dir, sid), os.path.join(a.mapper, top, name)))
    else:
        if not a.orig_skill_dir:
            print("LAUNCH_ERROR: нужен orig_skill_dir или --mapper")
            return 3
        jobs.append((a.run_dir, a.orig_skill_dir))

    rc = 0
    for run_dir, orig in jobs:
        try:
            d = stage_one(run_dir, orig, gate_py)
            sid = os.path.basename(run_dir)
            print(f"{sid}\t{os.path.basename(run_dir)}\tbase(e={d['base']['effective_errors']},"
                  f"w={d['base']['warnings']})\tcand(e={d['candidate']['effective_errors']},"
                  f"w={d['candidate']['warnings']})\tgate={d['status']}")
            if d["status"] == "rejected":
                rc = 1
        except Exception as exc:  # noqa: BLE001
            print(f"{os.path.basename(run_dir)}\tERROR\t{exc}")
            rc = 3
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
