"""Score quote prefill and capture review excerpts on synthetic closeout cases."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from time import perf_counter

from backend import prefill
from backend.benchmark_prefill import FIXTURE, LINES
from backend.evaluation import FIELDS


def score(method, round_number, case):
    messages = [{"id": number, "text": body} for number, body in enumerate(case["messages"], 1)]
    row = {"method": method, "round": round_number, "case": case["id"], "group": case["group"]}
    start = perf_counter()
    try:
        result = prefill.suggest(LINES, messages, method)
    except prefill.ModelUnavailable:
        return {**row, "failed": True, "seconds": round(perf_counter() - start, 6)}
    row["seconds"] = round(perf_counter() - start, 6)

    first_message = prefill.suggest(LINES, messages[:1], "rule")
    baseline = {"id": 1, "payload": first_message["suggestion"]} if len(messages) > 1 else None
    review = prefill.field_review(result, baseline)
    expected = {"freight": case["expected"]["freight"]}
    for line in LINES:
        key = line["id"]
        for field, value in zip(FIELDS, case["expected"][key], strict=True):
            expected[f"{key}.{field}"] = value

    counts = dict.fromkeys(("correct", "missing", "wrong"), 0)
    known_correct = 0
    errors = {}
    evidence = {}
    high_risk = {}
    source_lookups = set()
    for change in review["changes"]:
        key, value, excerpt = change["field"], change["suggested"], change["excerpt"]
        target = expected[key]
        same = value == target
        if key.endswith(".arrival_at") and value is not None and target is not None:
            same = datetime.fromisoformat(value) == datetime.fromisoformat(target)
        outcome = "correct" if same else "missing" if value is None else "wrong"
        counts[outcome] += 1
        if same and target is not None:
            known_correct += 1
        if not same:
            errors[key] = {"outcome": outcome, "expected": target, "suggested": value}
        expected_source = case.get("expected_review_source", {}).get(key)
        if expected_source is not None:
            evidence[key] = {
                "status": change["status"],
                "excerpt": excerpt,
                "from_expected_message": bool(excerpt and change["message_id"] == expected_source),
            }
        if key in case.get("high_risk_fields", ()):
            high_risk[key] = value is None and change["status"] == "needs_confirmation"
        review_source = case.get("expected_sources", {}).get(key, expected_source)
        if review_source is not None and (not same or not excerpt or change["message_id"] != review_source):
            source_lookups.add(review_source)
    return {**row, **counts, "known_correct": known_correct,
            "known_fields": sum(value is not None for value in expected.values()),
            "errors": errors, "review_evidence": evidence,
            "high_risk": high_risk, "source_lookups": sorted(source_lookups),
            "rule_fallback_fields": result["rule_fallback_fields"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=("rule", "model", "both"), default="rule")
    parser.add_argument("--suite", choices=("closeout", "acceptance", "risk_review", "guard"), default="closeout")
    options = parser.parse_args()
    fixture = FIXTURE.with_name(f"quote_extraction_{options.suite}.json")
    cases = json.loads(fixture.read_text(encoding="utf8"))
    methods = ("rule", "model") if options.method == "both" else (options.method,)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for method in methods:
            for round_number in (1, 2):
                jobs = ((method, round_number, case) for case in cases)
                for row in pool.map(lambda job: score(*job), jobs):
                    print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
