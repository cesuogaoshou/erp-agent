from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import select

from backend.evaluation import FIELDS, QuoteVersion, evaluate
from backend.storage import (
    begin_read, commit_write, decisions, drafts, lock_requisition, messages, quotes, requisitions,
    submissions, versions,
)


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote_version_id: int


class DraftIn(SubmitIn):
    quote_id: int


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: int
    decision: Literal["approved", "rejected"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None

    @model_validator(mode="after")
    def require_rejection_reason(self):
        if self.decision == "rejected" and not self.reason:
            raise ValueError("驳回须填写原因。")
        return self


def latest_confirmed(connection, quote_id):
    return connection.execute(select(versions).where(
        versions.c.quote_id == quote_id,
        versions.c.payload["confirmed"].as_boolean().is_(True),
    ).order_by(versions.c.id.desc()).limit(1)).mappings().one_or_none()


def lock_parent_requisition(connection, table, row_id):
    # Call before any other SQL. The preliminary lookup only reads immutable ownership.
    sqlite = connection.dialect.name == "sqlite"
    if sqlite:
        lock_requisition(connection, None)
    req_id = connection.scalar(select(table.c.requisition_id).where(table.c.id == row_id))
    if not sqlite:
        # End the ownership lookup snapshot before taking the parent row lock.
        connection.rollback()
        if req_id is not None:
            lock_requisition(connection, req_id)


def terms(payload):
    version = QuoteVersion.model_validate(payload)
    return (
        version.freight, version.accept_extra,
        {key: tuple(getattr(line, field) for field in FIELDS) for key, line in version.lines.items()},
    )


def invalidate_on_change(connection, quote_id, previous, current):
    if current.confirmed and previous is not None and terms(previous["payload"]) != terms(current.model_dump()):
        connection.execute(drafts.update().where(
            drafts.c.quote_id == quote_id, drafts.c.status == "pending",
        ).values(status="needs_recheck"))


def register(app, transaction, identity, read_requisition, require_buyer, error):
    @app.get("/api/requisitions/{req_id}/drafts")
    def list_drafts(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        read_requisition(connection, req_id, actor)
        latest_submission = select(submissions.c.id).where(
            submissions.c.draft_id == drafts.c.id
        ).order_by(submissions.c.id.desc()).limit(1).scalar_subquery()
        rows = connection.execute(select(
            drafts.c.id, drafts.c.quote_id, quotes.c.vendor, drafts.c.status,
            drafts.c.quote_version_id, latest_submission.label("submission_id"),
        ).join(quotes, quotes.c.id == drafts.c.quote_id).where(
            drafts.c.requisition_id == req_id).order_by(drafts.c.id.desc())).mappings()
        return [dict(row) for row in rows]

    def read_draft(connection, draft_id, actor):
        unavailable = error(404, "draft_not_found", "未找到采购草稿。")
        row = connection.execute(select(drafts).where(drafts.c.id == draft_id)).mappings().one_or_none()
        if row is None:
            raise unavailable
        req = read_requisition(connection, row["requisition_id"], actor, unavailable=unavailable)
        return row, req

    def current_evaluation(connection, req, quote_id, version_id):
        quote = connection.execute(select(quotes).where(
            quotes.c.id == quote_id, quotes.c.requisition_id == req["id"]
        )).mappings().one_or_none()
        if quote is None:
            raise error(404, "quote_not_found", "未找到该请购单的商家报价。")
        version = latest_confirmed(connection, quote_id)
        if version is None or version["id"] != version_id:
            raise error(409, "quote_version_conflict", "请刷新并核对当前报价版本。")
        result = evaluate(req, QuoteVersion.model_validate(version["payload"]))
        if result["status"] != "feasible":
            raise error(409, "quote_not_feasible", "报价尚未核验为可行。")
        return quote, result

    @app.post("/api/requisitions/{req_id}/drafts", status_code=201)
    def create_draft(req_id: str, data: DraftIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_requisition(connection, req_id)
        req = read_requisition(connection, req_id, actor)
        require_buyer(actor, req)
        current_evaluation(connection, req, data.quote_id, data.quote_version_id)
        values = dict(requisition_id=req_id, quote_id=data.quote_id,
                      quote_version_id=data.quote_version_id, status="draft")
        draft_id = connection.execute(drafts.insert().values(**values)).inserted_primary_key[0]
        commit_write(connection)
        return {"id": draft_id, **values}

    @app.get("/api/drafts/{draft_id}")
    def draft_detail(draft_id: int, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        draft, _ = read_draft(connection, draft_id, actor)
        result = []
        for row in connection.execute(select(submissions).where(
            submissions.c.draft_id == draft_id).order_by(submissions.c.id)).mappings():
            decision = connection.execute(select(decisions).where(
                decisions.c.submission_id == row["id"])).mappings().one_or_none()
            result.append({**row, "decision": dict(decision) if decision else None})
        return {**draft, "submission_id": result[-1]["id"] if result else None, "submissions": result}

    @app.post("/api/drafts/{draft_id}/submit")
    def submit(draft_id: int, data: SubmitIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, drafts, draft_id)
        draft, req = read_draft(connection, draft_id, actor)
        require_buyer(actor, req)
        if draft["status"] not in {"draft", "needs_recheck"}:
            raise error(409, "draft_state_conflict", "该草稿当前不能提交。")
        pending = connection.scalar(select(drafts.c.id).where(
            drafts.c.requisition_id == req["id"], drafts.c.status == "pending"))
        if pending is not None:
            raise error(409, "pending_draft_exists", "该请购单已有待审批方案。")
        quote, result = current_evaluation(connection, req, draft["quote_id"], data.quote_version_id)
        evidence_ids = {source for line in result["lines"].values() for source in line["sources"].values()}
        evidence_ids.add(result["freight_source"])
        evidence = connection.execute(select(messages.c.id, messages.c.text).where(
            messages.c.id.in_(evidence_ids)).order_by(messages.c.id)).mappings()
        snapshot = {**result, "vendor": quote["vendor"], "budget": req["budget"], "requisition_lines": req["lines"],
                    "messages": [dict(row) for row in evidence],
                    "extra_quantity_accepted": any(line["purchase_quantity"] > line["requested_quantity"]
                                                   for line in result["lines"].values())}
        submission_id = connection.execute(submissions.insert().values(
            draft_id=draft_id, quote_version_id=data.quote_version_id, buyer=actor,
            submitted_at=datetime.now(UTC).isoformat(), snapshot=snapshot)).inserted_primary_key[0]
        connection.execute(drafts.update().where(drafts.c.id == draft_id).values(
            status="pending", quote_version_id=data.quote_version_id))
        commit_write(connection)
        return {"id": draft_id, "status": "pending", "submission_id": submission_id, "snapshot": snapshot}

    @app.post("/api/drafts/{draft_id}/abandon")
    def abandon(draft_id: int, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, drafts, draft_id)
        draft, req = read_draft(connection, draft_id, actor)
        require_buyer(actor, req)
        if draft["status"] != "needs_recheck":
            raise error(409, "draft_state_conflict", "只有需重新核验的方案可以放弃。")
        connection.execute(drafts.update().where(drafts.c.id == draft_id).values(status="abandoned"))
        commit_write(connection)
        return {"id": draft_id, "status": "abandoned"}

    @app.post("/api/drafts/{draft_id}/decision")
    def decide(draft_id: int, data: DecisionIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, drafts, draft_id)
        draft, req = read_draft(connection, draft_id, actor)
        if actor.role != "approver":
            raise error(403, "approver_required", "只有负责人可以审批。")
        current = connection.scalar(select(submissions.c.id).where(
            submissions.c.draft_id == draft_id).order_by(submissions.c.id.desc()).limit(1))
        if draft["status"] != "pending" or req["status"] != "open" or current != data.submission_id:
            raise error(409, "approval_conflict", "审批状态或版本已变化，请刷新并核对当前方案。")
        connection.execute(decisions.insert().values(
            **data.model_dump(), actor=actor, decided_at=datetime.now(UTC).isoformat()))
        connection.execute(drafts.update().where(drafts.c.id == draft_id).values(status=data.decision))
        if data.decision == "approved":
            connection.execute(requisitions.update().where(
                requisitions.c.id == req["id"]).values(status="closed"))
        commit_write(connection)
        return {"id": draft_id, "status": data.decision, "submission_id": current}
