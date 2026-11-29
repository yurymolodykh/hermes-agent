from cron import delivery_queue, executions, jobs, scheduler


def test_dedupe(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    text = "Итог: собрал отчёт, artifacts/report.pdf готов"
    monkeypatch.setattr(scheduler, "run_job", lambda job, **kw: (True, "raw", text, None))
    job = jobs.create_job(prompt="p", schedule="every 1h", deliver="telegram:fixture")
    for _ in range(2):
        scheduler.run_one_job(jobs.claim_job_for_fire(job["id"], return_job=True, force=True))
        ex = executions.latest_execution(job["id"])
        q = delivery_queue.get_status(ex["id"])
        print("RUN", ex.get("delivery_outcome"), q and q["status"])
    ledger = tmp_path / "cron" / "cron-digest-seen.json"
    print("LEDGER", ledger.exists() and ledger.read_text())
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    print("JOURNAL", log.exists() and log.read_text())
