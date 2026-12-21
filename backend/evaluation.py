from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Money = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Quantity = Annotated[int, Field(strict=True, gt=0, le=10**6)]
FIELDS = ("unit_price", "available_quantity", "package_multiple", "arrival_at")
SourceField = Literal["unit_price", "available_quantity", "package_multiple", "arrival_at"]


class QuoteLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit_price: Money | None = None
    available_quantity: Annotated[int, Field(strict=True, ge=0, le=10**6)] | None = None
    package_multiple: Quantity | None = None
    arrival_at: AwareDatetime | None = None
    sources: dict[SourceField, int] = Field(default_factory=dict)


class QuoteVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed: bool = False
    accept_extra: bool = False
    freight: Money | None = None
    freight_source: int | None = None
    lines: dict[str, QuoteLine]


def evaluate(req, version):
    missing = [] if version.confirmed else ["quote_not_confirmed"]
    failures = []
    if version.freight is None:
        missing.append("missing_freight")
    result_lines = {}
    for req_line in req["lines"]:
        line_id = req_line["id"]
        line = version.lines.get(line_id, QuoteLine())
        quantity = req_line["quantity"]
        line_missing = [f"missing_{field}" for field in FIELDS if getattr(line, field) is None]
        line_failures = []
        multiple = line.package_multiple
        purchase_quantity = None if multiple is None else ((quantity + multiple - 1) // multiple) * multiple
        if purchase_quantity is not None and purchase_quantity > quantity and not version.accept_extra:
            line_missing.append("extra_quantity_not_confirmed")
        minimum_needed = quantity if purchase_quantity is None else purchase_quantity
        if line.available_quantity is not None and line.available_quantity < minimum_needed:
            line_failures.append("insufficient_quantity")
        if line.arrival_at is not None and line.arrival_at > datetime.fromisoformat(req_line["deadline"]):
            line_failures.append("late_arrival")
        missing.extend(line_missing)
        failures.extend(line_failures)
        amount = None if purchase_quantity is None or line.unit_price is None else purchase_quantity * line.unit_price
        result_lines[line_id] = {
            **line.model_dump(mode="json"), "requested_quantity": quantity,
            "purchase_quantity": purchase_quantity, "amount": amount,
            "reasons": line_failures + line_missing,
        }

    amounts = [line["amount"] for line in result_lines.values()]
    subtotal = None if None in amounts else sum(amounts)
    total = None if subtotal is None or version.freight is None else subtotal + version.freight
    difference = None if total is None else req["budget"] - total
    if difference is not None and difference < 0:
        failures.append("over_budget")
    return {
        "status": "infeasible" if failures else "needs_confirmation" if missing else "feasible",
        "reasons": list(dict.fromkeys(failures + missing)), "confirmed": version.confirmed and not missing,
        "lines": result_lines, "subtotal": subtotal, "freight": version.freight,
        "freight_source": version.freight_source, "total": total, "budget_difference": difference,
    }
