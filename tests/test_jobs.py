"""JobQueue (spec §10): FIFO jobs table, retry-with-backoff, one worker. run_once
is driven synchronously (no sleeps); the worker test uses asyncio.run since
pytest-asyncio is intentionally absent."""
import asyncio
import json
import logging
import threading
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from mem.cli.main import app
from mem.entity import format_ts
from mem.errors import IdempotencyConflictError, NotFoundError
from mem.jobs import MAX_ATTEMPTS, JobQueue
from mem.ops_db import open_ops
from mem.service import MemService

runner = CliRunner()


@pytest.fixture
def q():
    return JobQueue(open_ops(":memory:"))


def _st(q, jid):
    return q.ops.execute("SELECT status, attempts, run_after, last_error FROM jobs WHERE id=?",
                         (jid,)).fetchone()


def test_enqueue_runs_handlers_in_fifo_order_marks_done_then_drains(q):
    order = []
    q.register("t", lambda p: order.append(p["n"]))
    ids = [q.enqueue("t", {"n": n}) for n in (1, 2, 3)]
    while q.run_once():
        pass
    assert order == [1, 2, 3]  # FIFO by enqueue id
    assert all(_st(q, i)["status"] == "done" for i in ids)
    assert q.run_once() is False  # drained


def test_completed_job_exposes_json_result(q):
    q.register("t", lambda p: {"paper_id": f"paper-{p['n']}"})
    jid = q.enqueue("t", {"n": 7})
    assert q.run_once() is True
    job = q.list()[0]
    assert job["id"] == jid
    assert job["result"] == {"paper_id": "paper-7"}


def test_results_serialize_models_and_none_and_survive_reopening(tmp_path):
    class Result(BaseModel):
        paper_id: str

    path = tmp_path / "ops.db"
    q = JobQueue(open_ops(path))
    q.register("model", lambda _: Result(paper_id="paper-1"))
    q.register("none", lambda _: None)
    model_id = q.enqueue("model", {})
    none_id = q.enqueue("none", {})
    assert q.run_once() and q.run_once()

    q.ops.close()
    reopened = JobQueue(open_ops(path))
    assert reopened.get(model_id)["result"] == {"paper_id": "paper-1"}
    assert reopened.get(none_id)["result"] is None
    with pytest.raises(NotFoundError):
        reopened.get(9999)
    reopened.ops.close()


def test_failure_backs_off_is_not_yet_due_then_fails_on_third_attempt(q):
    q.register("boom", lambda p: (_ for _ in ()).throw(RuntimeError("nope")))
    jid = q.enqueue("boom", {})
    for attempt in (1, 2):
        assert q.run_once() is True  # handler raises -> requeued with backoff
        row = _st(q, jid)
        assert row["status"] == "queued" and row["attempts"] == attempt
        assert row["run_after"] > format_ts(datetime.now(UTC))  # backed off into the future
        assert q.run_once() is False  # not yet due -> nothing runs
        q.ops.execute("UPDATE jobs SET run_after=NULL WHERE id=?", (jid,))
        q.ops.commit()
    assert q.run_once() is True  # third attempt -> permanent failure
    failed = _st(q, jid)
    assert failed["status"] == "failed" and failed["attempts"] == MAX_ATTEMPTS
    assert "RuntimeError" in failed["last_error"] and "nope" in failed["last_error"]
    # a failed job still exposes no result, only the diagnostic
    assert q.get(jid)["result"] is None and "RuntimeError" in q.get(jid)["last_error"]
    q.retry(jid)  # failed -> queued, attempts and backoff reset from the top
    reset = _st(q, jid)
    assert reset["status"] == "queued" and reset["attempts"] == 0 and reset["run_after"] is None


def test_unknown_type_fails_immediately_with_message(q, caplog):
    jid = q.enqueue("mystery", {})
    with caplog.at_level(logging.WARNING):
        assert q.run_once() is True
    failed = _st(q, jid)
    assert failed["status"] == "failed"
    assert "no handler" in caplog.text and "mystery" in caplog.text
    assert "mystery" in failed["last_error"]


def test_last_error_cleared_after_transient_failure_then_success(q):
    calls = {"n": 0}

    def flaky(p):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient boom")

    q.register("flaky", flaky)
    jid = q.enqueue("flaky", {})
    assert q.run_once() is True  # first attempt fails, backs off, error recorded
    backed_off = _st(q, jid)
    assert backed_off["status"] == "queued"
    assert "RuntimeError" in backed_off["last_error"] and "transient boom" in backed_off["last_error"]

    q.ops.execute("UPDATE jobs SET run_after=NULL WHERE id=?", (jid,))
    q.ops.commit()
    assert q.run_once() is True  # second attempt succeeds
    done = _st(q, jid)
    assert done["status"] == "done" and done["last_error"] is None


def test_idempotent_enqueue_replays_same_id_and_conflicts_on_change(q):
    q.register("t", lambda p: None)
    a = q.enqueue("t", {"x": 1}, idempotency_key="k")
    b = q.enqueue("t", {"x": 1}, idempotency_key="k")  # same key + request -> replay, no new row
    assert a == b and q.ops.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    with pytest.raises(IdempotencyConflictError):  # same key, different request -> conflict
        q.enqueue("t", {"x": 2}, idempotency_key="k")


def test_jobs_list_route_and_retry_via_cli(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.jobs.register("t", lambda p: None)
    jid = svc.jobs.enqueue("t", {"a": 1})
    data = json.loads(runner.invoke(app, ["--json", "jobs", "list"]).output)
    assert data[0]["id"] == jid and data[0]["type"] == "t" and data[0]["status"] == "queued"
    shown = json.loads(runner.invoke(app, ["--json", "jobs", "show", str(jid)]).output)
    assert shown["id"] == jid and shown["result"] is None
    svc.jobs.ops.execute("UPDATE jobs SET status='failed' WHERE id=?", (jid,))
    svc.jobs.ops.commit()
    assert runner.invoke(app, ["jobs", "retry", str(jid)]).exit_code == 0
    assert svc.jobs.list()[0]["status"] == "queued"
    svc.close()


def test_list_filters_by_status_and_honors_limit_in_sql(q):
    q.register("t", lambda p: None)
    ids = [q.enqueue("t", {"n": n}) for n in range(4)]
    q.ops.execute("UPDATE jobs SET status='failed' WHERE id IN (?, ?)", (ids[0], ids[1]))
    q.ops.commit()
    assert [j["id"] for j in q.list(status="failed")] == [ids[1], ids[0]]
    assert [j["id"] for j in q.list(status="queued")] == [ids[3], ids[2]]
    assert [j["id"] for j in q.list(limit=1)] == [ids[3]]
    assert [j["id"] for j in q.list(limit=1, status="failed")] == [ids[1]]


def test_jobs_list_cli_passes_limit_and_status_through_to_the_server(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.jobs.register("t", lambda p: None)
    ids = [svc.jobs.enqueue("t", {"n": n}) for n in range(3)]
    svc.jobs.ops.execute("UPDATE jobs SET status='failed' WHERE id=?", (ids[0],))
    svc.jobs.ops.commit()
    data = json.loads(runner.invoke(app, ["--json", "jobs", "list", "--limit", "2"]).output)
    assert [j["id"] for j in data] == [ids[2], ids[1]]
    failed = json.loads(runner.invoke(app, ["--json", "jobs", "list", "--status", "failed"]).output)
    assert [j["id"] for j in failed] == [ids[0]]
    assert runner.invoke(app, ["jobs", "list", "--status", "bogus"]).exit_code != 0
    help_text = runner.invoke(app, ["jobs", "list", "--help"]).output
    assert "--limit" in help_text and "--status" in help_text and "50" in help_text
    svc.close()


def test_jobs_list_human_is_one_line_per_job_and_show_carries_the_traceback(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.jobs.register("boom", lambda p: (_ for _ in ()).throw(RuntimeError("nope")))
    jid = svc.jobs.enqueue("boom", {})
    svc.jobs.run_once()
    listed = runner.invoke(app, ["jobs", "list"]).output.strip()
    assert len(listed.splitlines()) == 1  # multi-line tracebacks stay out of the list
    assert f"{jid} boom" in listed and "RuntimeError: nope" in listed
    assert "Traceback" not in listed
    shown = runner.invoke(app, ["jobs", "show", str(jid)]).output
    assert "Traceback (most recent call last)" in shown and "RuntimeError: nope" in shown
    svc.close()


def test_worker_runs_a_job_then_stops_cleanly(q):
    ran = threading.Event()
    q.register("t", lambda p: ran.set())
    q.enqueue("t", {})

    async def _drive():
        stop = asyncio.Event()
        task = asyncio.create_task(q.worker(stop, poll=0.01))
        await asyncio.to_thread(ran.wait, 2)  # block until the handler ran (or time out)
        stop.set()
        await asyncio.wait_for(task, timeout=1)  # stop wakes the loop immediately -> clean exit

    asyncio.run(_drive())
    assert ran.is_set()
