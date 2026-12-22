"""Прогон GEPA по одному навыку: изоляция кандидата, оптимизация, holdout до/после,
вердикт принят/отклонён, guard'ы владельца, учёт времени/токенов, докатка (resume).

Использование: run_skill.py <skill_dir> --dataset datasets/<id>.json --out runs/<id>/
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

import gepa
from gepa.adapters.default_adapter.default_adapter import (
    DefaultAdapter, EvaluationResult)


class GuardedAdapter(DefaultAdapter):
    """DefaultAdapter + алгоритмические guard'ы: кандидат с нарушением получает
    нулевой балл без вызова модели (рефлексия GEPA видит причину)."""

    def __init__(self, model, evaluator, *, seed: str, task_inputs: list[str]):
        super().__init__(model=model, evaluator=evaluator)
        self.seed = seed
        self.task_inputs = task_inputs
        self.guard_violations: dict[str, list[str]] = {}

    def evaluate(self, batch, candidate, capture_traces=False):
        body = candidate.get("system_prompt", "")
        viol = common.guard_candidate(self.seed, self.seed, body, self.task_inputs)
        self.guard_violations[body[:80]] = viol
        if viol:
            from gepa.core.adapter import EvaluationBatch
            fb = "Кандидат отклонён guard'ами: " + "; ".join(viol)
            return EvaluationBatch(
                outputs=[{"full_assistant_response": ""} for _ in batch],
                scores=[0.0] * len(batch),
                trajectories=[{"data": d, "full_assistant_response": "",
                               "feedback": fb} for d in batch] if capture_traces else None,
                objective_scores=None)
        try:
            return super().evaluate(batch, candidate, capture_traces=capture_traces)
        except RuntimeError as exc:
            # технический сбой модели на батче (напр. EMPTY-LENGTH после эскалации):
            # ноль с явной обратной связью, прогон не рвётся; сбой симметричен всем кандидатам
            from gepa.core.adapter import EvaluationBatch
            fb = f"Технический сбой оценки: {type(exc).__name__}: {str(exc)[:200]}"
            return EvaluationBatch(
                outputs=[{"full_assistant_response": ""} for _ in batch],
                scores=[0.0] * len(batch),
                trajectories=[{"data": d, "full_assistant_response": "",
                               "feedback": fb} for d in batch] if capture_traces else None,
                objective_scores=None)


class TokenCapStopper:
    def __init__(self, cap: int):
        self.cap = cap

    def __call__(self, gepa_state) -> bool:
        return common.USAGE.snapshot()["total_tokens"] > self.cap


def make_evaluator():
    def evaluator(data, response):
        task = json.loads(data["answer"])
        score, fb = common.evaluate_task(task, response)
        return EvaluationResult(score=score, feedback=fb or "Ответ корректен.",
                                objective_scores=None)
    return evaluator


def eval_holdout(adapter, holdout_data, candidate):
    batch = adapter.evaluate(holdout_data, candidate, capture_traces=True)
    per = [{"id": json.loads(d["answer"])["id"], "input": d["input"][:120],
            "score": s, "response": (o["full_assistant_response"] or "")[:300],
            "feedback": t["feedback"][:200]}
           for d, s, o, t in zip(holdout_data,
                                 batch.scores, batch.outputs, batch.trajectories)]
    score = sum(batch.scores) / len(batch.scores) if batch.scores else 0.0
    return score, per


def run(skill_dir: str, dataset_path: str, out_dir: str, *,
        max_metric_calls: int = 24, time_cap: int = 600, token_cap: int = 150000,
        seed_rng: int = 0) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    report_path = os.path.join(out_dir, "report.json")
    if os.path.exists(report_path):
        try:
            r = json.load(open(report_path))
            if r.get("status") in ("done", "error"):
                r["resumed"] = True
                return r
        except Exception:
            pass

    t0 = time.time()
    ds = common.load_dataset(dataset_path)
    sk = common.read_skill(os.path.join(skill_dir, "SKILL.md"))
    seed = common.isolate_body(sk["body"])
    task_inputs = [t["input"] for t in ds["train"] + ds["holdout"]]

    def to_data(tasks):
        return [{"input": t["input"],
                 "additional_context": {"checker": json.dumps(t["checker"], ensure_ascii=False)},
                 "answer": json.dumps({"id": t["id"], **t}, ensure_ascii=False)}
                for t in tasks]

    train_data = to_data(ds["train"])
    holdout_data = to_data(ds["holdout"])

    adapter = GuardedAdapter(common.task_lm, make_evaluator(),
                             seed=seed, task_inputs=task_inputs)
    seed_candidate = {"system_prompt": seed}
    usage0 = common.USAGE.snapshot()

    report = {"skill": ds["skill"], "status": "error", "dataset": {
        "n_tasks": ds["n_tasks"], "train": len(ds["train"]), "holdout": len(ds["holdout"]),
        "skill_sha256": ds["skill_sha256"]},
        "seed_chars": len(seed), "seed_truncated": len(sk["body"]) > len(seed),
        "limits": {"max_metric_calls": max_metric_calls, "time_cap_s": time_cap,
                   "token_cap": token_cap, "eval_max_tokens": common.EVAL_MAX_TOKENS,
                   "reflect_max_tokens": common.REFLECT_MAX_TOKENS}}

    # holdout ДО (baseline = изолированная копия инструкции)
    try:
        before_score, before_per = eval_holdout(adapter, holdout_data, seed_candidate)
    except RuntimeError as exc:
        report["holdout_before"] = {"score": None, "error": str(exc)[:300]}
        report["verdict"] = "отклонён"
        report["verdict_reason"] = f"технический сбой baseline-оценки: {exc}"[:400]
        report["status"] = "error"
        report["usage"] = common.USAGE.snapshot()
        report["wall_s"] = round(time.time() - t0, 1)
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        return report
    report["holdout_before"] = {"score": before_score, "tasks": before_per}

    gepa_error = None
    best = seed_candidate
    try:
        result = gepa.optimize(
            seed_candidate=seed_candidate,
            trainset=train_data,
            valset=holdout_data,
            adapter=adapter,
            reflection_lm=common.reflection_lm,
            max_metric_calls=max_metric_calls,
            stop_callbacks=gepa.CompositeStopper(
                gepa.MaxMetricCallsStopper(max_metric_calls),
                gepa.TimeoutStopCondition(time_cap),
                TokenCapStopper(token_cap), mode="any"),
            run_dir=os.path.join(out_dir, "gepa"),
            display_progress_bar=False,
            seed=seed_rng,
            raise_on_exception=True,
        )
        best = result.best_candidate
        report["gepa"] = {"total_metric_calls": getattr(result, "total_metric_calls", None),
                          "iterations": len(getattr(result, "candidates", []) or [])}
    except Exception as exc:
        gepa_error = f"{type(exc).__name__}: {exc}"
        report["gepa_error"] = gepa_error
        report["traceback"] = traceback.format_exc()[-2000:]

    # holdout ПОСЛЕ (лучший кандидат)
    if best is not seed_candidate:
        after_score, after_per = eval_holdout(adapter, holdout_data, best)
    else:
        after_score, after_per = before_score, before_per
    report["holdout_after"] = {"score": after_score, "tasks": after_per}

    guard_final = common.guard_candidate(seed, seed, best.get("system_prompt", ""), task_inputs)
    fm_ok = sk["frontmatter"] == common.split_skill(sk["raw"])[0]
    report["guard_final"] = guard_final
    report["frontmatter_byte_equal"] = fm_ok  # frontmatter не мутируется по построению

    u = common.USAGE.snapshot()
    usage = {k: u[k] - usage0[k] for k in u}
    report["usage"] = usage
    report["wall_s"] = round(time.time() - t0, 1)

    improved = after_score > before_score
    report["verdict"] = "принят" if (improved and not guard_final and not gepa_error) else "отклонён"
    report["verdict_reason"] = (
        f"holdout {before_score:.3f} -> {after_score:.3f}; guard={'ok' if not guard_final else guard_final}; "
        f"gepa_error={gepa_error or 'нет'}")
    report["gate_status"] = "pending"  # заполняет gate_stage.py на t480s (штатный валидатор)
    report["status"] = "done"

    # артефакты для очереди ревью и штатного валидатора
    cand_body = best.get("system_prompt", "")
    with open(os.path.join(out_dir, "candidate_SKILL.md"), "w", encoding="utf-8") as f:
        f.write(sk["frontmatter"] + cand_body)
    with open(os.path.join(out_dir, "candidate_body.md"), "w", encoding="utf-8") as f:
        f.write(cand_body)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("skill_dir")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-metric-calls", type=int, default=24)
    ap.add_argument("--time-cap", type=int, default=600)
    ap.add_argument("--token-cap", type=int, default=150000)
    a = ap.parse_args()
    rep = run(a.skill_dir, a.dataset, a.out, max_metric_calls=a.max_metric_calls,
              time_cap=a.time_cap, token_cap=a.token_cap)
    print(json.dumps({"skill": rep["skill"], "verdict": rep.get("verdict"),
                      "before": rep.get("holdout_before", {}).get("score"),
                      "after": rep.get("holdout_after", {}).get("score"),
                      "usage": rep.get("usage"), "wall_s": rep.get("wall_s")},
                     ensure_ascii=False))
