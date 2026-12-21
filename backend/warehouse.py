from collections import Counter
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from backend.evaluation import Quantity
from backend.fulfillment import ReceiptText, approved_submission
from backend.storage import (
    begin_read, commit_write, lock_requisition, receipts, warehouse_issue_adjustments, warehouse_movements,
)


class StockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_ref: ReceiptText


class IssueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_ref: ReceiptText
    line_id: ReceiptText
    quantity: Quantity
    recipient: ReceiptText


class AdjustmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adjustment_ref: ReceiptText
    issue_ref: ReceiptText
    kind: Literal["return", "void"]
    quantity: Quantity
    reason: ReceiptText


def warehouse_view(connection, approved):
    if approved is None:
        return {"lines": [], "pending": [], "movements": [], "adjustments": []}
    submission_id = approved["id"]
    accepted = connection.execute(select(
        receipts.c.receipt_ref, receipts.c.line_id, receipts.c.quantity,
    ).where(receipts.c.submission_id == submission_id).order_by(receipts.c.id)).mappings().all()
    movements = [dict(row) for row in connection.execute(select(
        warehouse_movements.c.kind, warehouse_movements.c.reference, warehouse_movements.c.line_id,
        warehouse_movements.c.quantity, warehouse_movements.c.recorded_at, warehouse_movements.c.recipient,
    ).where(warehouse_movements.c.submission_id == submission_id).order_by(warehouse_movements.c.id)).mappings()]
    adjustments = [dict(row) for row in connection.execute(select(
        warehouse_issue_adjustments.c.adjustment_ref, warehouse_movements.c.reference.label("issue_ref"),
        warehouse_issue_adjustments.c.kind, warehouse_movements.c.line_id,
        warehouse_issue_adjustments.c.quantity, warehouse_issue_adjustments.c.reason,
        warehouse_issue_adjustments.c.recorded_at,
    ).join(warehouse_movements, warehouse_movements.c.id == warehouse_issue_adjustments.c.issue_id)
    .where(warehouse_issue_adjustments.c.submission_id == submission_id,
           warehouse_movements.c.submission_id == submission_id)
    .order_by(warehouse_issue_adjustments.c.id)).mappings()]
    received, stocked, issued = Counter(), Counter(), Counter()
    posted = set()
    for row in accepted:
        received[row["line_id"]] += row["quantity"]
    for row in movements:
        if row["kind"] == "in":
            posted.add(row["reference"])
            stocked[row["line_id"]] += row["quantity"]
        else:
            issued[row["line_id"]] += row["quantity"]
    for row in adjustments:
        issued[row["line_id"]] -= row["quantity"]
    lines = []
    for item in approved["snapshot"]["requisition_lines"]:
        line_id = item["id"]
        lines.append({
            "line_id": line_id, "name": item["name"], "unit": item["unit"],
            "received_quantity": received[line_id], "stocked_quantity": stocked[line_id],
            "issued_quantity": issued[line_id], "available_quantity": stocked[line_id] - issued[line_id],
        })
    return {
        "lines": lines,
        "pending": [dict(row) for row in accepted if row["receipt_ref"] not in posted],
        "movements": movements,
        "adjustments": adjustments,
    }


def register(app, transaction, identity, read_requisition, error):
    path = "/api/requisitions/{req_id}/warehouse"

    def start_write(connection, req_id, actor):
        lock_requisition(connection, req_id)
        read_requisition(connection, req_id, actor)
        if actor.role != "warehouse":
            raise error(403, "warehouse_required", "只有库房人员可以办理库存登记。")
        approved = approved_submission(connection, req_id)
        if approved is None:
            raise error(409, "warehouse_not_approved", "获批后才能办理库存登记。")
        return approved, warehouse_view(connection, approved)

    @app.get(path)
    def read_warehouse(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        read_requisition(connection, req_id, actor)
        return warehouse_view(connection, approved_submission(connection, req_id))

    @app.post(path + "/stock-in")
    def stock_in(req_id: str, data: StockIn, actor: str = Depends(identity), connection=Depends(transaction)):
        approved, current = start_write(connection, req_id, actor)
        if any(row["kind"] == "in" and row["reference"] == data.receipt_ref for row in current["movements"]):
            return current
        receipt = next((row for row in current["pending"] if row["receipt_ref"] == data.receipt_ref), None)
        if receipt is None:
            raise error(404, "warehouse_receipt_not_found", "该请购单没有对应的验收记录。")
        connection.execute(warehouse_movements.insert().values(
            submission_id=approved["id"], kind="in", reference=data.receipt_ref,
            **receipt, recorded_at=datetime.now(UTC).isoformat(), actor=actor,
        ))
        result = warehouse_view(connection, approved)
        commit_write(connection)
        return result

    @app.post(path + "/issues")
    def issue(req_id: str, data: IssueIn, actor: str = Depends(identity), connection=Depends(transaction)):
        approved, current = start_write(connection, req_id, actor)
        prior = next((row for row in current["movements"]
                      if row["kind"] == "out" and row["reference"] == data.issue_ref), None)
        issue_terms = data.model_dump(exclude={"issue_ref"})
        if prior is not None:
            if any(prior[key] != value for key, value in issue_terms.items()):
                raise error(409, "warehouse_issue_ref_conflict", "领用凭据编号已用于其他登记内容。")
            return current
        line = next((row for row in current["lines"] if row["line_id"] == data.line_id), None)
        if line is None:
            raise error(404, "warehouse_line_not_found", "获批方案没有该物料。")
        if data.quantity > line["available_quantity"]:
            raise error(409, "warehouse_insufficient_stock", "领用数量超过当前可领数量。")
        connection.execute(warehouse_movements.insert().values(
            submission_id=approved["id"], kind="out", reference=data.issue_ref,
            **issue_terms, recorded_at=datetime.now(UTC).isoformat(), actor=actor,
        ))
        result = warehouse_view(connection, approved)
        commit_write(connection)
        return result

    @app.post(path + "/adjustments")
    def adjust_issue(req_id: str, data: AdjustmentIn, actor: str = Depends(identity), connection=Depends(transaction)):
        approved, current = start_write(connection, req_id, actor)
        terms = data.model_dump()
        prior = next((row for row in current["adjustments"] if row["adjustment_ref"] == data.adjustment_ref), None)
        if prior is not None:
            if any(prior[key] != value for key, value in terms.items()):
                raise error(409, "warehouse_adjustment_ref_conflict", "调整凭据编号已用于其他登记内容。")
            return current

        original = connection.execute(select(warehouse_movements.c.id, warehouse_movements.c.quantity).where(
            warehouse_movements.c.submission_id == approved["id"], warehouse_movements.c.kind == "out",
            warehouse_movements.c.reference == data.issue_ref,
        )).mappings().one_or_none()
        if original is None:
            raise error(404, "warehouse_issue_not_found", "该请购单没有对应的领用记录。")
        adjusted = sum(row["quantity"] for row in current["adjustments"] if row["issue_ref"] == data.issue_ref)
        if data.kind == "void" and (adjusted or data.quantity != original["quantity"]):
            raise error(409, "warehouse_void_not_allowed", "冲销须一次覆盖未发生调整的原领用数量。")
        if data.kind == "return" and data.quantity > original["quantity"] - adjusted:
            raise error(409, "warehouse_return_exceeds_issue", "退回数量超过该笔领用的剩余可退数量。")
        terms.pop("issue_ref")
        connection.execute(warehouse_issue_adjustments.insert().values(
            **terms, submission_id=approved["id"], issue_id=original["id"],
            recorded_at=datetime.now(UTC).isoformat(), actor=actor,
        ))
        result = warehouse_view(connection, approved)
        commit_write(connection)
        return result
