"""Compare delivery extraction on fixed synthetic samples through the API."""

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from alembic import command
from alembic.config import Config
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from backend.delivery_extraction import extract_delivery
from backend.main import create_app
from backend.seed import seed

ROOT = Path(__file__).resolve().parents[1]
PATH = "/api/requisitions/REQ-001/delivery-impact/extract"
HEADERS = {"Authorization": "Bearer campus-buyer"}
FIXTURES = ROOT / "tests/fixtures"
METHODS = ("rule", "expanded_rule", "model")


def normalized_batches(batches):
    return Counter((quantity, datetime.fromisoformat(arrival) if arrival else None)
                   for quantity, arrival in batches)


def score(expected, actual, source):
    by_line = {line["line_id"]: line for line in actual}
    failures = []
    unsupported = []
    for line_id, target in expected.items():
        line = by_line.get(line_id)
        if line and line["status"] != "needs_confirmation" and line["status"] != target["status"]:
            unsupported.append(line_id)
        if line is None or line["status"] != target["status"]:
            failures.append(f"{line_id}:status")
            continue
        batches = line["batches"]
        actual_batches = normalized_batches((row["quantity"], row["arrival_at"]) for row in batches)
        expected_batches = normalized_batches(target["batches"])
        if actual_batches != expected_batches:
            failures.append(f"{line_id}:batches")
            if actual_batches - expected_batches:
                unsupported.append(line_id)
        evidence = [row["evidence"] for row in batches]
        if line["status"] == "unchanged" or line["evidence"] is not None:
            evidence.append(line["evidence"])
        if any(not excerpt or excerpt not in source for excerpt in evidence):
            failures.append(f"{line_id}:evidence")
    return failures, unsupported


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=(*METHODS, "both", "all"), default="rule")
    parser.add_argument("--suite", choices=("original", "holdout"), default="original")
    options = parser.parse_args()
    methods = {"both": ("rule", "model"), "all": METHODS}.get(options.method, (options.method,))
    fixture = "delivery_extraction_holdout.json" if options.suite == "holdout" else "delivery_extraction.json"
    cases = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
    with TemporaryDirectory() as temporary:
        url = "sqlite:///" + (Path(temporary) / "evaluation.db").as_posix()
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "head")
        seed(url)
        with TestClient(create_app(url)) as client:
            lines = client.get("/api/requisitions/REQ-001", headers=HEADERS).json()["lines"]
            for method in methods:
                for case in cases:
                    start = perf_counter()
                    if method == "rule":
                        result = jsonable_encoder(extract_delivery(lines, case["text"], "rule"))
                        status = None
                    else:
                        api_method = "rule" if method == "expanded_rule" else method
                        response = client.post(PATH, headers=HEADERS, json={"method": api_method, "text": case["text"]})
                        result = response.json() if response.is_success else None
                        status = response.status_code
                    elapsed = perf_counter() - start
                    failures, unsupported = (score(case["expected"], result["lines"], case["text"])
                                             if result is not None else (["http_error"], []))
                    print(json.dumps({"method": method, "case": case["id"], "status": status,
                                      "pass": not failures, "failures": failures, "unsupported_lines": unsupported,
                                      "seconds": round(elapsed, 4)}), flush=True)


if __name__ == "__main__":
    main()
