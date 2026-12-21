from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from backend.evaluation import Quantity
from backend.fulfillment import ReceiptText, approved_submission, fulfillment
from backend.storage import begin_read, commit_write, lock_requisition, receipts, supplier_exceptions, supplier_replacements


class ExceptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    exception_ref: ReceiptText
    line_id: ReceiptText
    kind: Literal["shortage", "damage"]
    quantity: Quantity
    note: ReceiptText


class ReplacementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    exception_ref: ReceiptText
    receipt_ref: ReceiptText


def supplier_view(connection, approved):
    if approved is None:
        return {"submission_id": None, "lines": [], "exceptions": [], "available_receipts": []}
    submission_id = approved["id"]
    lines = [{key: line[key] for key in ("line_id", "name", "unit", "remaining_quantity")}
             for line in fulfillment(connection, approved)["lines"]]
    issues = connection.execute(select(supplier_exceptions).where(
        supplier_exceptions.c.submission_id == submission_id,
    ).order_by(supplier_exceptions.c.id)).mappings().all()
    delivery_rows = connection.execute(select(
        receipts.c.id, receipts.c.receipt_ref, receipts.c.line_id, receipts.c.quantity,
        supplier_replacements.c.exception_id,
    ).outerjoin(supplier_replacements, receipts.c.id == supplier_replacements.c.receipt_id).where(
        receipts.c.submission_id == submission_id,
    ).order_by(receipts.c.id)).mappings().all()
    replacements = defaultdict(list)
    for receipt in delivery_rows:
        if receipt["exception_id"] is not None:
            replacements[receipt["exception_id"]].append(
                {key: receipt[key] for key in ("receipt_ref", "quantity")})

    cases = []
    eligible = set()
    for issue in issues:
        linked = replacements[issue["id"]]
        case = {key: issue[key] for key in ("exception_ref", "line_id", "kind", "quantity", "note")}
        remaining = issue["quantity"] - sum(row["quantity"] for row in linked)
        matching = [
            receipt["receipt_ref"] for receipt in delivery_rows
            if receipt["exception_id"] is None and receipt["line_id"] == issue["line_id"]
            and receipt["id"] > issue["receipt_watermark"] and receipt["quantity"] <= remaining
        ]
        eligible.update(matching)
        cases.append({**case, "remaining_quantity": remaining, "replacements": linked,
                      "eligible_receipt_refs": matching})
    available = [
        {key: receipt[key] for key in ("receipt_ref", "line_id", "quantity")}
        for receipt in delivery_rows
        if receipt["receipt_ref"] in eligible
    ]
    return {"submission_id": submission_id, "lines": lines, "exceptions": cases, "available_receipts": available}


def register(app, transaction, identity, read_requisition, error):
    path = "/api/requisitions/{req_id}/supplier-exceptions"

    def start_write(connection, req_id, actor, submission_id):
        lock_requisition(connection, req_id)
        req = read_requisition(connection, req_id, actor)
        if actor.role != "buyer" or req["buyer"] != actor:
            raise error(403, "buyer_required", "只有该请购单的采购员可以登记供应商异常。")
        approved = approved_submission(connection, req_id)
        if approved is None:
            raise error(409, "supplier_exception_not_approved", "获批后才能登记供应商异常。")
        if approved["id"] != submission_id:
            raise error(409, "supplier_exception_version_conflict", "获批提交版本不一致，请刷新异常台账。")
        return approved

    @app.get(path)
    def read_supplier_exceptions(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        read_requisition(connection, req_id, actor)
        return supplier_view(connection, approved_submission(connection, req_id))

    @app.post(path)
    def record_exception(req_id: str, data: ExceptionIn, actor: str = Depends(identity),
                         connection=Depends(transaction)):
        approved = start_write(connection, req_id, actor, data.submission_id)
        current = supplier_view(connection, approved)
        existing = next((case for case in current["exceptions"] if case["exception_ref"] == data.exception_ref), None)
        terms = data.model_dump(exclude={"submission_id"})
        if existing is not None:
            if any(existing[key] != value for key, value in terms.items()):
                raise error(409, "supplier_exception_ref_conflict", "该异常凭据编号已用于其他内容。")
            return current
        line = next((row for row in current["lines"] if row["line_id"] == data.line_id), None)
        if line is None:
            raise error(404, "supplier_exception_line_not_found", "获批方案没有该物料。")
        outstanding = sum(case["remaining_quantity"] for case in current["exceptions"] if case["line_id"] == data.line_id)
        if data.quantity > line["remaining_quantity"] - outstanding:
            raise error(409, "supplier_exception_exceeds_unreceived", "异常数量超过尚未登记异常的未收数量。")
        watermark = connection.scalar(select(receipts.c.id).where(
            receipts.c.submission_id == data.submission_id,
        ).order_by(receipts.c.id.desc()).limit(1))
        connection.execute(supplier_exceptions.insert().values(
            **terms, submission_id=data.submission_id, receipt_watermark=watermark or 0,
            actor=actor, recorded_at=datetime.now(UTC).isoformat(),
        ))
        result = supplier_view(connection, approved)
        commit_write(connection)
        return result

    @app.post(path + "/replacements")
    def link_replacement(req_id: str, data: ReplacementIn, actor: str = Depends(identity),
                         connection=Depends(transaction)):
        approved = start_write(connection, req_id, actor, data.submission_id)
        prior_case = connection.execute(select(supplier_exceptions).where(
            supplier_exceptions.c.submission_id == data.submission_id,
            supplier_exceptions.c.exception_ref == data.exception_ref,
        )).mappings().one_or_none()
        if prior_case is None:
            raise error(404, "supplier_exception_not_found", "未找到对应的供应商异常。")
        receipt = connection.execute(select(
            receipts.c.id, receipts.c.line_id, receipts.c.quantity, supplier_replacements.c.exception_id,
        ).outerjoin(supplier_replacements, receipts.c.id == supplier_replacements.c.receipt_id).where(
            receipts.c.submission_id == data.submission_id, receipts.c.receipt_ref == data.receipt_ref,
        )).mappings().one_or_none()
        if receipt is None:
            raise error(404, "supplier_replacement_receipt_not_found", "未找到该获批方案的收货凭据。")
        if receipt["exception_id"] == prior_case["id"]:
            return supplier_view(connection, approved)
        if receipt["exception_id"] is not None:
            raise error(409, "supplier_replacement_receipt_conflict", "该收货凭据已关联其他异常。")

        current = supplier_view(connection, approved)
        case = next(row for row in current["exceptions"] if row["exception_ref"] == data.exception_ref)
        if (receipt["line_id"] != case["line_id"] or receipt["id"] <= prior_case["receipt_watermark"]
                or receipt["quantity"] > case["remaining_quantity"]):
            raise error(409, "supplier_replacement_receipt_ineligible", "收货须晚于异常登记，且整笔数量、物料符合该异常。")
        connection.execute(supplier_replacements.insert().values(
            exception_id=prior_case["id"], receipt_id=receipt["id"],
            actor=actor, recorded_at=datetime.now(UTC).isoformat(),
        ))
        result = supplier_view(connection, approved)
        commit_write(connection)
        return result
