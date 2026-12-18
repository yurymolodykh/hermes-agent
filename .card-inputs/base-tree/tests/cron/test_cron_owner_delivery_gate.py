"""Cron lane of the message-class contract: a finished job reaches a chat only as an
alert or a deliverable.

Pinned here, through the real scheduler path (``run_one_job`` → ``_save_compose_deliver``
→ delivery queue), with no model call:

* an unchanged duty report stays in ``cron/output/`` and is journalled as ``routine_digest``;
* a real ``hard`` failure is still delivered;
* the same report content is not sent twice (digest ledger, booked when the send is queued);
* ``[SILENT]`` keeps its own contract — the class gate sits beside it, not instead of it.
"""

from cron import delivery_queue, executions, jobs, scheduler


def _make_job(tmp_path, monkeypatch, text, *, deliver="telegram:fixture", run_job=None,
              monitor_script="duty_source.py"):
    """A job plus a fire helper: each call to ``fire()`` is one real scheduler run of THAT job."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(
        scheduler, "run_job",
        run_job or (lambda job, **kw: (True, "raw", text, None)),
    )
    job = jobs.create_job(prompt="p", schedule="every 1h", deliver=deliver,
                          monitor_script=monitor_script)

    def fire():
        fired = jobs.claim_job_for_fire(job["id"], return_job=True, force=True)
        assert isinstance(fired, dict), fired
        scheduler.run_one_job(fired)
        execution = executions.latest_execution(job["id"])
        return execution, delivery_queue.get_status(execution["id"])

    return job, fire


def _run(tmp_path, monkeypatch, text, **kw):
    """One fire of a fresh job: (job, execution, queue row)."""
    job, fire = _make_job(tmp_path, monkeypatch, text, **kw)
    execution, queued = fire()
    return job, execution, queued


def _journal(tmp_path):
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    if not log.exists():
        return []
    import json
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_unchanged_duty_report_never_reaches_the_chat(tmp_path, monkeypatch):
    job, execution, queued = _run(tmp_path, monkeypatch, "RAG-здоровье: changed: false, hard: [], soft: []")

    assert queued is None, "a routine digest must not be queued for delivery"
    assert execution["delivery_outcome"] == "suppressed"
    rows = _journal(tmp_path)
    assert [(r["task_id"], r["event_kind"], r["reason"]) for r in rows] == [
        (job["id"], "cron_report", "routine_digest"),
    ]
    # Journalled at the CONVERSATION, not the raw deliver spec: the summary groups by chat.
    assert (rows[0]["platform"], rows[0]["chat_id"]) == ("telegram", "fixture")


def test_hard_failure_is_delivered(tmp_path, monkeypatch):
    _job, execution, queued = _run(
        tmp_path, monkeypatch, "RAG-здоровье: changed: false; hard: [G3 index missing]; soft: []",
    )

    assert queued is not None and queued["status"] == "pending", "a hard failure must go out"
    assert execution["delivery_outcome"] == "queued", execution["delivery_outcome"]
    assert _journal(tmp_path) == []


def test_deliverable_report_is_delivered(tmp_path, monkeypatch):
    _job, _execution, queued = _run(tmp_path, monkeypatch, "Отчёт готов: /var/reports/rag.pdf")
    assert queued is not None, "a report handing over a file is a deliverable"
    assert _journal(tmp_path) == []


def test_identical_report_is_not_delivered_twice(tmp_path, monkeypatch):
    text = "Собрал сводку: /var/reports/rag-health.pdf"
    _job, fire = _make_job(tmp_path, monkeypatch, text)
    _first_execution, first_queued = fire()
    assert first_queued is not None

    ledger = tmp_path / "cron" / "cron-digest-seen.json"
    assert ledger.exists(), "the queued send must book its digest key"
    assert len(ledger.read_text(encoding="utf-8")) > 0

    second_execution, second_queued = fire()
    assert second_queued is None, "the same content must not be sent a second time"
    assert second_execution["delivery_outcome"] == "suppressed"
    reasons = [r["reason"] for r in _journal(tmp_path)]
    assert reasons and reasons[-1].startswith("duplicate:")


def test_silent_contract_still_suppresses_without_journalling_a_class(tmp_path, monkeypatch):
    _job, _execution, queued = _run(tmp_path, monkeypatch, "[SILENT]")
    assert queued is None
    assert _journal(tmp_path) == [], "the model's own silence is not a policy suppression"


def test_ordinary_job_report_is_never_reclassified(tmp_path, monkeypatch):
    """Scope guard: the owner created this job to report every run, so its text is the answer
    they asked for. Only monitor/digest jobs are subject to the routine-digest rule."""
    _job, execution, queued = _run(
        tmp_path, monkeypatch, "Проверил журналы, всё в порядке.", monitor_script=None,
    )
    assert queued is not None, "an ordinary job's success report must reach the chat"
    assert execution["delivery_outcome"] == "queued"
    assert _journal(tmp_path) == []
