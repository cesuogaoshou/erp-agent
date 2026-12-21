from collections import Counter
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from backend.evaluation import Quantity
from backend.storage import begin_read, commit_write, decisions, drafts, lock_requisition, receipts, submissions


ReceiptText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ReceiptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    line_id: ReceiptText
    receipt_ref: ReceiptText
    quantity: Quantity


def approved_submission(connection, req_id):
    return connection.execute(select(submissions.c.id, submissions.c.snapshot).join(
        drafts, drafts.c.id == submissions.c.draft_id,
    ).join(decisions, decisions.c.submission_id == submissions.c.id).where(
        drafts.c.requisition_id == req_id, decisions.c.decision == "approved",
    )).mappings().one_or_none()


def fulfillment(connection, approved):
    if approved is None:
        return {"plan": None, "lines": [], "receipts": []}

    submission_id = approved["id"]
    snapshot = approved["snapshot"]
    history = [
        dict(row) for row in connection.execute(select(
            receipts.c.receipt_ref, receipts.c.line_id, receipts.c.quantity, receipts.c.recorded_at,
        ).where(receipts.c.submission_id == submission_id).order_by(receipts.c.id)).mappings()
    ]
    totals = Counter()
    for row in history:
        totals[row["line_id"]] += row["quantity"]
    lines = []
    for item in snapshot["requisition_lines"]:
        line_id = item["id"]
        terms = snapshot["lines"][line_id]
        ordered = terms["purchase_quantity"]
        received = totals[line_id]
        lines.append({
            "line_id": line_id, "name": item["name"], "unit": item["unit"],
            "ordered_quantity": ordered, "received_quantity": received,
            "remaining_quantity": ordered - received, "promised_arrival_at": terms["arrival_at"],
        })
    status = "awaiting_receipt"
    if history:
        status = "partial" if any(line["remaining_quantity"] for line in lines) else "received"
    return {
        "plan": {"submission_id": submission_id, "vendor": snapshot["vendor"], "status": status},
        "lines": lines, "receipts": history,
    }


def register(app, transaction, identity, read_requisition, error):
    path = "/api/requisitions/{req_id}/fulfillment"

    @app.get(path)
    def read_fulfillment(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        read_requisition(connection, req_id, actor)
        return fulfillment(connection, approved_submission(connection, req_id))

    @app.post(path + "/receipts")
    def record_receipt(req_id: str, data: ReceiptIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_requisition(connection, req_id)
        req = read_requisition(connection, req_id, actor)
        if actor.role != "buyer" or req["buyer"] != actor:
            raise error(403, "buyer_required", "只有该请购单的采购员可以登记收货。")
        approved = approved_submission(connection, req_id)
        if approved is None:
            raise error(409, "fulfillment_not_approved", "方案获批后才能登记收货。")
        if approved["id"] != data.submission_id:
            raise error(409, "fulfillment_version_conflict", "获批提交版本不一致，请刷新收货台账。")

        current = fulfillment(connection, approved)
        prior = next((row for row in current["receipts"] if row["receipt_ref"] == data.receipt_ref), None)
        if prior is not None:
            if prior["line_id"] != data.line_id or prior["quantity"] != data.quantity:
                raise error(409, "receipt_ref_conflict", "该收货凭据编号已用于其他登记内容。")
            return current

        line = next((row for row in current["lines"] if row["line_id"] == data.line_id), None)
        if line is None:
            raise error(404, "receipt_line_not_found", "获批方案没有该物料。")
        if data.quantity > line["remaining_quantity"]:
            raise error(409, "receipt_exceeds_remaining", "本次实收数量超过获批方案的未收数量。")
        connection.execute(receipts.insert().values(
            **data.model_dump(), buyer=actor, recorded_at=datetime.now(UTC).isoformat(),
        ))
        result = fulfillment(connection, approved)
        commit_write(connection)
        return result
