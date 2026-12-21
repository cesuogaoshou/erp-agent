import logging
import time
from uuid import uuid4

from fastapi import Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, or_, select

from backend.approvals import latest_confirmed, lock_parent_requisition
from backend.prefill import ModelUnavailable, field_review, suggest
from backend.storage import begin_read, commit_write, messages, prefill_jobs, quotes, requisitions, versions

MAX_ATTEMPTS = 3
LEASE_SECONDS = 90


class EnqueueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


def input_state(connection, quote_id):
    statement = select(messages.c.id, messages.c.text).where(
        messages.c.quote_id == quote_id
    ).order_by(messages.c.id)
    raw = [dict(row) for row in connection.execute(statement).mappings()]
    baseline = latest_confirmed(connection, quote_id)
    latest = connection.scalar(select(versions.c.id).where(
        versions.c.quote_id == quote_id
    ).order_by(versions.c.id.desc()).limit(1))
    snapshot = {
        "message_ids": [row["id"] for row in raw],
        "baseline_id": baseline["id"] if baseline else None, "version_id": latest,
    }
    return snapshot, raw, baseline


def read_job(connection, quote_id, job_id=None):
    statement = select(prefill_jobs).where(prefill_jobs.c.quote_id == quote_id)
    if job_id is not None:
        statement = statement.where(prefill_jobs.c.id == job_id)
    return connection.execute(statement.order_by(prefill_jobs.c.id.desc()).limit(1)).mappings().one_or_none()


def current_job(connection, quote_id, job_id):
    row = read_job(connection, quote_id, job_id)
    return row is not None and row["status"] == "succeeded" and row["snapshot"] == input_state(connection, quote_id)[0]


def project(row, snapshot, *, detail=False):
    if row is None:
        return {"job": None}
    stale = row["snapshot"] != snapshot
    job = {
        "id": row["id"], "status": "stale" if stale else row["status"],
        "error": None if stale else row["error"],
    }
    if detail and job["status"] == "succeeded":
        job["result"] = row["result"]
    return {"job": job}


def register(app, transaction, identity, editable_quote, error, limiter=None):
    path = "/api/quotes/{quote_id}/prefill-jobs"

    @app.post(path, status_code=202)
    def enqueue(quote_id: int, data: EnqueueIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, quotes, quote_id)
        editable_quote(connection, quote_id, actor)
        snapshot, raw, _ = input_state(connection, quote_id)
        if sum(len(item["text"]) for item in raw) > 32000:
            raise error(422, "prefill_input_too_large", "报价原文过长，请继续人工核对。")
        latest = read_job(connection, quote_id)
        if latest is not None and latest["snapshot"] == snapshot and latest["status"] != "failed":
            return project(latest, snapshot)
        if limiter is not None:
            limiter.admit(actor)
        result = connection.execute(prefill_jobs.insert().values(
            quote_id=quote_id, status="queued", snapshot=snapshot, attempts=0,
        ))
        response = project(read_job(connection, quote_id, result.inserted_primary_key[0]), snapshot)
        commit_write(connection)
        return response

    @app.get(path)
    def latest_job(quote_id: int, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        editable_quote(connection, quote_id, actor)
        return project(read_job(connection, quote_id), input_state(connection, quote_id)[0])

    @app.get(path + "/{job_id}")
    def job_detail(quote_id: int, job_id: int, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        editable_quote(connection, quote_id, actor)
        job = read_job(connection, quote_id, job_id)
        if job is None:
            raise error(404, "prefill_job_not_found", "未找到预填任务。")
        return project(job, input_state(connection, quote_id)[0], detail=True)


def claim_job(engine, *, now=None):
    now = int(time.time()) if now is None else int(now)
    with engine.connect() as connection:
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        eligible = or_(prefill_jobs.c.status == "queued", and_(
            prefill_jobs.c.status == "running", prefill_jobs.c.lease_until <= now,
        ))
        statement = select(prefill_jobs).where(eligible).order_by(prefill_jobs.c.id).limit(1)
        if connection.dialect.name == "mysql":
            statement = statement.with_for_update(skip_locked=True)
        while row := connection.execute(statement).mappings().one_or_none():
            if row["attempts"] >= MAX_ATTEMPTS:
                connection.execute(prefill_jobs.update().where(prefill_jobs.c.id == row["id"]).values(
                    status="failed", error="任务多次中断，请重新提交。", lease_until=None, claim_token=None,
                ))
                continue
            changes = {
                "status": "running", "attempts": row["attempts"] + 1,
                "claim_token": uuid4().hex, "lease_until": now + LEASE_SECONDS,
            }
            connection.execute(prefill_jobs.update().where(prefill_jobs.c.id == row["id"]).values(**changes))
            commit_write(connection)
            return {**row, **changes}
        commit_write(connection)
    return None


def finish_job(engine, job, *, result=None, error=None):
    with engine.connect() as connection:
        update = connection.execute(prefill_jobs.update().where(
            prefill_jobs.c.id == job["id"], prefill_jobs.c.status == "running",
            prefill_jobs.c.claim_token == job["claim_token"],
        ).values(
            status="failed" if error else "succeeded", result=result, error=error,
            claim_token=None, lease_until=None,
        ))
        commit_write(connection)
        return update.rowcount == 1


def run_once(engine):
    job = claim_job(engine)
    if job is None:
        return False
    with engine.connect() as connection:
        begin_read(connection)
        snapshot, raw, baseline = input_state(connection, job["quote_id"])
        req = connection.execute(select(requisitions.c.lines, requisitions.c.status).join(
            quotes, quotes.c.requisition_id == requisitions.c.id,
        ).where(quotes.c.id == job["quote_id"])).mappings().one()
    if snapshot != job["snapshot"] or req["status"] != "open":
        finish_job(engine, job, error="报价已更新，请重新提交。")
        return True
    try:
        result = field_review(suggest(req["lines"], raw, "model"), baseline)
    except ModelUnavailable as exc:
        finish_job(engine, job, error=str(exc))
    except Exception as exc:
        logging.getLogger(__name__).error("Prefill job %s failed during extraction: %s", job["id"], type(exc).__name__)
        finish_job(engine, job, error="报价提取未完成，请重试或继续人工录入。")
    else:
        finish_job(engine, job, result=result)
    return True
