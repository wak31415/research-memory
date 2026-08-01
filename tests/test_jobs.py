"""JobQueue (spec §10): FIFO jobs table, retry-with-backoff, one worker. run_once
is driven synchronously (no sleeps); the worker test uses asyncio.run since
pytest-asyncio is intentionally absent."""
import asyncio
import json
import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from mem.cli.main import app
from mem.entity import format_ts
from mem.errors import IdempotencyConflictError, NotFoundError, PermanentJobError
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


def test_permanent_error_fails_immediately_keeping_the_diagnostic(q):
    """A handler that knows retrying cannot help (a 4xx from an upstream API,
    a misconfiguration) raises PermanentJobError -> failed on attempt 1, no backoff."""
    def boom(payload):
        raise PermanentJobError("bad api key: retrying cannot fix this") from ValueError("403")

    q.register("perm", boom)
    jid = q.enqueue("perm", {})
    assert q.run_once() is True
    failed = _st(q, jid)
    assert failed["status"] == "failed" and failed["attempts"] == 1  # no retries burned
    assert failed["run_after"] is None
    assert "retrying cannot fix this" in failed["last_error"]
    assert "ValueError" in failed["last_error"]  # the cause is preserved for jobs show
    assert q.run_once() is False  # nothing requeued
    q.retry(jid)  # an operator who fixed the config can still requeue it by hand
    assert _st(q, jid)["status"] == "queued"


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


def test_list_filters_by_type_alongside_status_in_sql(q):
    q.register("a", lambda p: None)
    q.register("b", lambda p: None)
    ids = {t: [q.enqueue(t, {"n": n}) for n in range(2)] for t in ("a", "b")}
    q.ops.execute("UPDATE jobs SET status='failed' WHERE id IN (?, ?)", (ids["a"][0], ids["b"][0]))
    q.ops.commit()
    assert [j["id"] for j in q.list(job_type="a")] == [ids["a"][1], ids["a"][0]]
    assert [j["id"] for j in q.list(job_type="b", status="failed")] == [ids["b"][0]]
    assert q.list(job_type="nosuch") == []


def test_jobs_list_cli_filters_by_type_server_side(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    for job_type in ("paper.ingest", "other"):
        svc.jobs.register(job_type, lambda p: None)
        svc.jobs.enqueue(job_type, {})
    data = json.loads(runner.invoke(
        app, ["--json", "jobs", "list", "--type", "paper.ingest"]).output)
    assert [j["type"] for j in data] == ["paper.ingest"]
    assert "--type" in runner.invoke(app, ["jobs", "list", "--help"]).output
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

def _fail_all(jobs):
    jobs.ops.execute("UPDATE jobs SET status='failed', attempts=3")
    jobs.ops.commit()


def test_failed_ids_lists_failed_jobs_oldest_first_optionally_by_type(q):
    q.register("a", lambda p: None)
    ids = [q.enqueue("a", {"n": 1}), q.enqueue("b", {"n": 2}), q.enqueue("a", {"n": 3})]
    assert q.failed_ids() == []  # queued jobs are not failed
    _fail_all(q)
    assert q.failed_ids() == ids
    assert q.failed_ids(job_type="b") == [ids[1]]


def test_jobs_retry_failed_requeues_every_failed_job_and_honors_type(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.jobs.register("t", lambda p: None)
    ids = [svc.jobs.enqueue("t", {"n": 1}), svc.jobs.enqueue("u", {"n": 2})]
    _fail_all(svc.jobs)
    typed = json.loads(runner.invoke(app, ["--json", "jobs", "retry", "--failed",
                                           "--type", "u"]).output)
    assert typed == {"count": 1, "ids": [ids[1]]}
    assert {j["id"]: j["status"] for j in svc.jobs.list()} == {ids[0]: "failed", ids[1]: "queued"}
    res = runner.invoke(app, ["jobs", "retry", "--failed"])
    assert res.exit_code == 0 and f"requeued 1 failed job: {ids[0]}" in res.output
    assert all(j["status"] == "queued" and j["attempts"] == 0 for j in svc.jobs.list())
    assert "requeued 0 failed jobs" in runner.invoke(app, ["jobs", "retry", "--failed"]).output
    svc.close()


def test_list_and_failed_ids_filter_by_type_falling_back_to_the_action_prefix(q):
    ingest = [q.enqueue("action.paper.ingest", {"n": n}) for n in range(2)]
    other = q.enqueue("sync", {})
    q.ops.execute("UPDATE jobs SET status='failed' WHERE id IN (?, ?)", (ingest[0], other))
    q.ops.commit()
    # `mem action invoke paper.ingest` enqueues `action.paper.ingest`; the short form finds it
    assert [j["id"] for j in q.list(job_type="paper.ingest")] == [ingest[1], ingest[0]]
    assert q.failed_ids(job_type="paper.ingest") == [ingest[0]]
    assert [j["id"] for j in q.list(job_type="action.paper.ingest")] == [ingest[1], ingest[0]]
    assert [j["id"] for j in q.list(job_type="sync", status="failed")] == [other]
    assert q.list(job_type="nosuch") == [] and q.failed_ids(job_type="nosuch") == []


def test_a_literal_job_type_is_never_shadowed_by_its_action_prefixed_namesake(q):
    literal, prefixed = q.enqueue("sync", {}), q.enqueue("action.sync", {})
    assert [j["id"] for j in q.list(job_type="sync")] == [literal]  # exact match wins outright
    assert [j["id"] for j in q.list(job_type="action.sync")] == [prefixed]


def test_jobs_cli_type_filters_accept_the_unprefixed_action_name(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    ids = [svc.jobs.enqueue("action.paper.ingest", {"n": n}) for n in range(2)]
    svc.jobs.ops.execute("UPDATE jobs SET status='failed' WHERE id=?", (ids[0],))
    svc.jobs.ops.commit()
    listed = json.loads(runner.invoke(
        app, ["--json", "jobs", "list", "--type", "paper.ingest"]).output)
    assert [j["id"] for j in listed] == [ids[1], ids[0]]  # was a silent empty match
    assert json.loads(runner.invoke(
        app, ["--json", "jobs", "list", "--type", "action.paper.ingest"]).output) == listed
    assert runner.invoke(app, ["jobs", "list", "--type", "nosuch"]).output.strip() == "(no jobs)"
    retried = json.loads(runner.invoke(
        app, ["--json", "jobs", "retry", "--failed", "--type", "paper.ingest"]).output)
    assert retried == {"count": 1, "ids": [ids[0]]}
    svc.close()


def _drain(q):
    while q.run_once():
        pass


def test_lane_defaults_to_payload_project_then_job_type_and_can_be_overridden(q):
    ids = [q.enqueue("t", {"project": "alpha"}), q.enqueue("t", {"n": 1}),
           q.enqueue("t", {"project": "alpha", "n": 2}, lane="beta")]
    lanes = [q.ops.execute("SELECT lane FROM jobs WHERE id=?", (i,)).fetchone()["lane"]
             for i in ids]
    assert lanes == ["alpha", "t", "beta"]


def test_ready_jobs_take_turns_across_lanes_so_a_bulk_batch_starves_nobody(q):
    """#128: one agent's bulk batch must not push a second agent's first job to the
    back of the queue. Lanes take turns; ids stay FIFO within a lane."""
    order = []
    q.register("t", lambda p: order.append(p["n"]))
    for n in ("a1", "a2", "a3", "a4"):
        q.enqueue("t", {"n": n, "project": "alpha"})
    for n in ("b1", "b2"):  # a second agent, enqueued entirely behind the first batch
        q.enqueue("t", {"n": n, "project": "beta"})
    _drain(q)
    assert order == ["a1", "b1", "a2", "b2", "a3", "a4"]


def test_bulk_retry_requeues_old_ids_without_jumping_a_newer_lane(q):
    """`mem jobs retry --failed` resurrects low ids; they keep their lane, so they
    interleave with newer work instead of preempting all of it."""
    order = []
    q.register("t", lambda p: order.append(p["n"]))
    for n in ("a1", "a2", "a3"):
        q.enqueue("t", {"n": n, "project": "alpha"})
    _fail_all(q)
    for n in ("b1", "b2"):
        q.enqueue("t", {"n": n, "project": "beta"})
    for job_id in q.failed_ids():
        q.retry(job_id)
    _drain(q)
    assert order == ["a1", "b1", "a2", "b2", "a3"]


def test_a_lane_backed_off_into_the_future_neither_runs_early_nor_blocks_another(q):
    order = []
    q.register("t", lambda p: order.append(p["n"]))
    later = format_ts(datetime.now(UTC) + timedelta(hours=1))
    backed_off = q.enqueue("t", {"n": "alpha", "project": "alpha"})
    q.ops.execute("UPDATE jobs SET run_after=? WHERE id=?", (later, backed_off))
    q.ops.commit()
    q.enqueue("t", {"n": "beta", "project": "beta"})
    _drain(q)
    assert order == ["beta"]  # due-only selection survives the round robin
    assert _st(q, backed_off)["status"] == "queued"


def test_jobs_retry_force_requeues_a_running_job_while_plain_retry_refuses(tmp_path,
                                                                          cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.jobs.register("t", lambda p: None)
    jid = svc.jobs.enqueue("t", {})
    svc.jobs.ops.execute("UPDATE jobs SET status='running', attempts=1 WHERE id=?", (jid,))
    svc.jobs.ops.commit()
    plain = runner.invoke(app, ["jobs", "retry", str(jid)])  # refused, and says so
    assert plain.exit_code == 0 and f"job {jid}: running" in plain.output
    assert svc.jobs.get(jid)["status"] == "running"
    forced = runner.invoke(app, ["jobs", "retry", str(jid), "--force"])
    assert forced.exit_code == 0 and f"job {jid}: queued" in forced.output
    assert svc.jobs.get(jid)["status"] == "queued"
    svc.close()


@pytest.mark.parametrize("args", [[], ["1", "--failed"], ["1", "--type", "t"],
                                  ["--failed", "--force"]])
def test_jobs_retry_rejects_missing_or_conflicting_selection(tmp_path, cli_transport, args):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    res = runner.invoke(app, ["jobs", "retry", *args])
    assert res.exit_code == 1 and "--failed" in res.output and "Traceback" not in res.output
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


def test_reclaim_running_requeues_orphans_leaving_attempts_untouched(q, caplog):
    q.register("t", lambda p: None)
    orphan, healthy = q.enqueue("t", {"n": 1}), q.enqueue("t", {"n": 2})
    q.ops.execute("UPDATE jobs SET status='running', attempts=2, run_after=? WHERE id=?",
                  ("2999-01-01T00:00:00Z", orphan))
    q.ops.commit()
    with caplog.at_level(logging.WARNING):
        assert q.reclaim_running() == [orphan]
    row = _st(q, orphan)
    assert row["status"] == "queued" and row["attempts"] == 2  # the attempt died, it didn't fail
    assert row["run_after"] is None  # due now, not parked behind a stale backoff
    assert f"job {orphan} (t)" in caplog.text
    assert _st(q, healthy)["status"] == "queued"  # a queued sibling is untouched
    assert q.reclaim_running() == []  # nothing left running -> no-op on the next start


def test_worker_start_reclaims_a_job_left_running_by_a_dead_worker(q):
    ran = threading.Event()
    q.register("t", lambda p: ran.set())
    jid = q.enqueue("t", {})
    q.ops.execute("UPDATE jobs SET status='running', attempts=1 WHERE id=?", (jid,))
    q.ops.commit()

    async def _drive():
        stop = asyncio.Event()
        task = asyncio.create_task(q.worker(stop, poll=0.01))
        await asyncio.to_thread(ran.wait, 2)  # the orphan must be picked up without help
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(_drive())
    assert ran.is_set()
    done = _st(q, jid)
    assert done["status"] == "done" and done["attempts"] == 1  # reclamation burned no attempt
