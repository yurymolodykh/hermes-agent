"""Генератор проверочных наборов по SKILL.md.

Один вызов модели на навык: 12 задач (10–20 допустимо), из них не менее 6 с
программной метрикой (contains_all/contains_any/regex), остальные — рубрика с
LLM-судьёй. Разделение train/holdout без пересечения: holdout = последние 4
задачи (детерминированно, по позиции в валидном JSON).

Использование: gen_dataset.py <skill_dir> [--out datasets/<id>.json] [--tasks 12]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

GEN_PROMPT = """Ты составляешь проверочный набор для тестирования инструкции навыка (skill instruction).
Ниже — текст инструкции навыка (между разделителями ===).

===
{skill}
===

Составь РОВНО {n} проверочных задач: это запросы пользователя, на которые агент, следующий данной инструкции, обязан ответить правильно.

Требования:
1. Язык запросов — тот же, на котором написана инструкция (русская инструкция — русские запросы).
2. Запросы должны решаться ЗНАНИЯМИ из инструкции (термины, процедуры, форматы, команды, ограничения из текста). Не выдумывай факты, которых в инструкции нет.
3. Не менее 6 задач должны иметь программную проверку: поле "checker" вида
   {{"type":"contains_all","spec":["подстрока1","подстрока2"]}} — все подстроки обязаны присутствовать в правильном ответе;
   {{"type":"contains_any","spec":["а","б"]}} — хотя бы одна;
   {{"type":"regex","spec":"регулярное выражение"}}.
   Подстроки — точные термины/команды из области инструкции (в нижнем регистре, без ё).
4. Остальные задачи — checker {{"type":"rubric","spec":"краткий критерий приёмки ответа"}}.
5. Запросы не должны повторять друг друга.
6. Выведи ТОЛЬКО JSON-массив из {n} объектов вида
   {{"id":"t1","input":"...","checker":{{...}}}}
   без пояснений и без markdown-ограждения."""


def extract_json_array(text: str):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.DOTALL).strip()
    start = t.find("[")
    end = t.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array in model output")
    return json.loads(t[start:end + 1])


def validate_tasks(tasks: list, n: int) -> list:
    ok: list = []
    seen: set[str] = set()
    for i, t in enumerate(tasks):
        try:
            inp = str(t["input"]).strip()
            ch = t["checker"]
            ctype = ch["type"]
            spec = ch["spec"]
            if ctype in ("contains_all", "contains_any"):
                spec = [str(x) for x in spec if str(x).strip()]
                if not spec:
                    continue
            elif ctype == "regex":
                re.compile(str(spec))
            elif ctype == "rubric":
                spec = str(spec).strip()
                if not spec:
                    continue
            else:
                continue
            if not inp or inp.lower() in seen:
                continue
            seen.add(inp.lower())
            ok.append({"id": f"t{i+1}", "input": inp, "checker": {"type": ctype, "spec": spec}})
        except Exception:
            continue
    if len(ok) < 10:
        raise ValueError(f"only {len(ok)} valid tasks (need >=10)")
    return ok[:max(n, 10)]


def gen_one(skill_dir: str, n: int = 12, out: str | None = None) -> dict:
    skill_path = os.path.join(skill_dir, "SKILL.md")
    sk = common.read_skill(skill_path)
    body = sk["body"][:8000]
    prompt = GEN_PROMPT.format(skill=body, n=n)
    last_err = None
    for attempt in range(3):
        try:
            raw = common.call_model([{"role": "user", "content": prompt}],
                                    common.GEN_MAX_TOKENS, kind="gen", timeout=600)
            tasks = validate_tasks(extract_json_array(raw), n)
            break
        except Exception as exc:  # повтор с той же пробы — дешёвая докатка
            last_err = exc
    else:
        raise RuntimeError(f"dataset generation failed: {last_err}")
    holdout_n = max(3, len(tasks) // 4)
    ds = {
        "skill": common.skill_id(skill_dir),
        "skill_path": skill_dir,
        "skill_sha256": hashlib.sha256(sk["raw"].encode()).hexdigest(),
        "n_tasks": len(tasks),
        "train": tasks[:-holdout_n],
        "holdout": tasks[-holdout_n:],
        "split_rule": "holdout = последние ceil(n/4) задач валидного массива; пересечений нет",
    }
    assert not (set(t["id"] for t in ds["train"]) & set(t["id"] for t in ds["holdout"]))
    if out:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(ds, f, ensure_ascii=False, indent=1)
    return ds


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("skill_dir")
    ap.add_argument("--out", default=None)
    ap.add_argument("--tasks", type=int, default=12)
    a = ap.parse_args()
    out = a.out or os.path.join(os.environ.get("GEPA_DATASETS", "datasets"),
                                common.skill_id(a.skill_dir) + ".json")
    ds = gen_one(a.skill_dir, a.tasks, out)
    print(json.dumps({"skill": ds["skill"], "n": ds["n_tasks"],
                      "train": len(ds["train"]), "holdout": len(ds["holdout"]),
                      "out": out, "usage": common.USAGE.snapshot()}))
