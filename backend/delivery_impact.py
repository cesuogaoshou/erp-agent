from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

COMMITMENT_TEXT_LIMIT = 1000
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMMITMENT_TEXT_LIMIT)]
Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
Scenario = Literal["baseline", "late", "duplicate", "dispatch_only"]

SCENARIOS = {
    "baseline": "基准：在途按期到校",
    "late": "独立在途晚到",
    "duplicate": "商家首批在快照中重复出现",
    "dispatch_only": "独立在途只承诺发货",
}


class Commitment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_id: Text
    batch_id: Text
    quantity: Count
    arrival_at: AwareDatetime | None
    evidence: Text
    matches_spec: bool = True


class ImpactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: Scenario
    commitments: Annotated[list[Commitment], Field(min_length=1, max_length=30)]


class ImpactInputError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def sample_commitments():
    return [
        Commitment(line_id="BAG", batch_id="SUP-BAG-1", quantity=20,
                   arrival_at="2026-12-18T12:00:00+08:00", evidence="商家更正：首批20个周五中午到校。"),
        Commitment(line_id="BAG", batch_id="SUP-BAG-2", quantity=40,
                   arrival_at="2026-12-19T12:00:00+08:00", evidence="商家更正：剩下40个周六中午到校。"),
        Commitment(line_id="BADGE", batch_id="SUP-BADGE-1", quantity=60,
                   arrival_at="2026-12-18T12:00:00+08:00", evidence="原演示承诺：60张参赛证周五中午到校。"),
    ]


def snapshot(scenario):
    arrival = {
        "late": "2026-12-18T18:00:00+08:00",
        "dispatch_only": None,
    }.get(scenario, "2026-12-18T16:00:00+08:00")
    evidence = {
        "late": "模拟在途：独立批次10个，周五18:00到校。",
        "dispatch_only": "模拟在途：独立批次10个，只有周五发货承诺。",
    }.get(scenario, "模拟在途：独立批次10个，周五16:00到校。")
    in_transit = [Commitment(line_id="BAG", batch_id="IN-BAG-1", quantity=10,
                             arrival_at=arrival, evidence=evidence)]
    if scenario == "duplicate":
        in_transit.append(sample_commitments()[0].model_copy(update={"evidence": "模拟在途快照中重复记录的商家首批。"}))
    return in_transit


def calculate_impact(req_lines, inputs):
    lines = {line["id"]: line for line in req_lines}
    covered = {batch.line_id for batch in inputs.commitments}
    if covered != set(lines):
        raise ImpactInputError("commitment_lines_required", "请逐项核对各请购行的交付计划。无供给时可录入 0。")

    sources = {line_id: [] for line_id in lines}
    sources["BAG"].append({
        "batch_id": "STOCK-BAG", "kind": "stock", "quantity": 15, "reserved": 5,
        "included": 10, "pending": 0, "arrival_at": None, "reason": "stock_after_reservation",
        "evidence": "模拟库房快照：同规格现货15个，其中5个已被其他活动预留。",
    })
    seen = {}
    batches = [("supplier", batch) for batch in inputs.commitments]
    batches += [("inbound", batch) for batch in snapshot(inputs.scenario)]
    for kind, batch in batches:
        if batch.batch_id == "STOCK-BAG":
            raise ImpactInputError("conflicting_batch", "交付批次编号与在库记录冲突，请重新核对。")
        deadline = datetime.fromisoformat(lines[batch.line_id]["deadline"])
        facts = (batch.line_id, batch.quantity, batch.arrival_at, batch.matches_spec)
        included = pending = 0
        if batch.batch_id in seen:
            if seen[batch.batch_id] != facts:
                raise ImpactInputError("conflicting_batch", "同一批次的物料、数量或到货时间冲突，请重新核对。")
            reason = "duplicate_batch"
        elif batch.quantity == 0:
            reason = "no_supply"
        elif not batch.matches_spec:
            reason = "spec_mismatch"
        elif batch.arrival_at is None:
            reason, pending = "arrival_unknown", batch.quantity
        elif batch.arrival_at > deadline:
            reason = "late_arrival"
        else:
            reason, included = "included", batch.quantity
        seen[batch.batch_id] = facts
        sources[batch.line_id].append({
            **batch.model_dump(mode="json", exclude={"line_id"}), "kind": kind, "reserved": 0,
            "included": included, "pending": pending, "reason": reason,
        })

    results = []
    for line_id, line in lines.items():
        rows = sources[line_id]
        available = sum(row["included"] for row in rows)
        pending = sum(row["pending"] for row in rows)
        results.append({
            "line_id": line_id, "name": line["name"], "unit": line["unit"],
            "required": line["quantity"], "deadline": line["deadline"], "available": available,
            "pending": pending, "shortage": max(0, line["quantity"] - available),
            "shortage_if_pending_arrives": max(0, line["quantity"] - available - pending),
            "sources": rows,
        })
    return results
