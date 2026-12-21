"""Compare field extraction on frozen fixtures. Human review time is measured separately."""

import argparse
import json
from datetime import datetime
from pathlib import Path
from time import perf_counter

from backend.evaluation import FIELDS
from backend.prefill import ModelUnavailable, suggest

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/quote_extraction.json"
LINES = [
    {"id": "BAG", "name": "定制帆布袋", "unit": "个", "quantity": 60},
    {"id": "BADGE", "name": "参赛证", "unit": "张", "quantity": 60},
]


def benchmark(method):
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
    totals = {"correct": 0, "missing": 0, "wrong": 0}
    for case in cases:
        messages = [{"id": i, "text": text} for i, text in enumerate(case["messages"], 1)]
        start = perf_counter()
        result = suggest(LINES, messages, method)["suggestion"]
        elapsed = perf_counter() - start
        expected = {"freight": case["expected"]["freight"]}
        actual = {"freight": result["freight"]}
        for line in LINES:
            key = line["id"]
            for field, value in zip(FIELDS, case["expected"][key], strict=True):
                expected[f"{key}.{field}"] = value
                actual[f"{key}.{field}"] = result["lines"][key][field]
        counts = dict.fromkeys(totals, 0)
        discrepancies = []
        for key, value in expected.items():
            prediction = actual[key]
            same = prediction == value
            if key.endswith(".arrival_at") and prediction is not None and value is not None:
                same = datetime.fromisoformat(prediction) == datetime.fromisoformat(value)
            outcome = "correct" if same else "missing" if prediction is None else "wrong"
            counts[outcome] += 1
            if not same:
                discrepancies.append(key)
        for key in totals:
            totals[key] += counts[key]
        print(json.dumps({"case": case["id"], **counts, "discrepancies": discrepancies,
                          "extraction_seconds": round(elapsed, 4)}))
    print(json.dumps({"method": method, **totals}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=["rule", "model"], default="rule")
    try:
        benchmark(parser.parse_args().method)
    except ModelUnavailable as exc:
        parser.exit(1, f"{exc}\n")
