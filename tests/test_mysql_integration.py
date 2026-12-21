"""Opt-in MySQL integration tests. Use a new, empty local erp_agent_test database."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url

from backend.main import create_app
from backend.seed import seed
from backend.storage import requisitions
from test_fulfillment import assert_failure, record, view as receiving
from test_quotes import BUYER, decide, make_draft, quotation, save, submit
from test_warehouse import issue, line_totals, stock_in, view as warehouse


@pytest.fixture(scope="module")
def mysql():
    connection_string = os.getenv("ERP_MYSQL_TEST_URL")
    if not connection_string:
        pytest.skip("Set ERP_MYSQL_TEST_URL to an empty local MySQL integration database")
    url = make_url(connection_string)
    if (
        url.drivername != "mysql+pymysql"
        or url.host not in {"localhost", "127.0.0.1", "::1"}
        or url.database != "erp_agent_test"
        or set(url.query) - {"charset"}
    ):
        pytest.fail("Use mysql+pymysql on loopback with an empty erp_agent_test database")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        if inspector.get_table_names() or inspector.get_view_names():
            pytest.fail("The dedicated erp_agent_test database must be empty before the suite")
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", connection_string.replace("%", "%%"))
        command.upgrade(config, "head")
        seed(connection_string)
        seed(connection_string)
        with TestClient(create_app(connection_string)) as client:
            yield client, engine
    finally:
        engine.dispose()


def test_mysql_approval_receipt_and_warehouse(mysql):
    client, _ = mysql
    quote, draft = make_draft(client, "MySQL 供应商")
    first = submit(client, draft, draft["quote_version_id"])
    assert first.is_success, first.text
    old = first.json()["submission_id"]

    updated = save(client, quote, quotation(quote["message_id"], freight=5000))
    assert_failure(decide(client, draft, old), 409, "approval_conflict")
    second = submit(client, draft, updated["version_id"])
    assert second.is_success, second.text
    approved = second.json()["submission_id"]
    assert approved != old
    assert_failure(decide(client, draft, old), 409, "approval_conflict")
    response = decide(client, draft, approved)
    assert response.is_success, response.text
    assert receiving(client)["plan"]["submission_id"] == approved

    barrier = Barrier(2, timeout=10)

    def receive(_):
        barrier.wait()
        return record(client, approved, "验收并发重试", 20)

    with ThreadPoolExecutor(2) as pool:
        accepted = list(pool.map(receive, range(2)))
    assert all(result.is_success for result in accepted), [result.text for result in accepted]
    saved = receiving(client)
    assert len(saved["receipts"]) == 1
    assert saved["receipts"][0]["quantity"] == 20

    response = stock_in(client, "验收并发重试")
    assert response.is_success, response.text

    def attempt_issue(ref):
        barrier.wait()
        return issue(client, ref, 15)

    with ThreadPoolExecutor(2) as pool:
        issued = list(pool.map(attempt_issue, ("并发领用 A", "并发领用 B")))
    assert sorted(result.status_code for result in issued) == [200, 409], [result.text for result in issued]
    assert_failure(next(result for result in issued if not result.is_success), 409, "warehouse_insufficient_stock")
    result = warehouse(client)
    assert line_totals(result) == (20, 20, 15, 5)
    assert [movement["kind"] for movement in result["movements"]] == ["in", "out"]


def test_mysql_requisition_lock_does_not_block_other_requisition(mysql):
    client, engine = mysql
    with engine.begin() as connection:
        original = connection.execute(select(requisitions).where(requisitions.c.id == "REQ-001")).mappings().one()
        connection.execute(requisitions.insert().values(**{**original, "id": "REQ-002", "status": "open"}))

    def create_second_quote():
        return client.post("/api/requisitions/REQ-002/quotes", headers=BUYER, json={
            "vendor": "独立活动供应商", "message": "活动物料报价原文",
        })

    with ThreadPoolExecutor(1) as pool:
        with engine.connect() as connection:
            connection.execute(select(requisitions.c.id).where(
                requisitions.c.id == "REQ-001",
            ).with_for_update()).scalar_one()
            response = pool.submit(create_second_quote).result(timeout=10)
            assert response.status_code == 201, response.text


def test_mysql_prefill_worker_claim_is_exclusive(mysql):
    from backend.prefill_jobs import claim_job, finish_job
    from test_prefill_jobs import details, queue

    client, engine = mysql
    with engine.begin() as connection:
        original = connection.execute(select(requisitions).where(requisitions.c.id == "REQ-001")).mappings().one()
        connection.execute(requisitions.insert().values(**{**original, "id": "REQ-JOBS", "status": "open"}))
    response = client.post("/api/requisitions/REQ-JOBS/quotes", headers=BUYER, json={
        "vendor": "后台任务验收商家", "message": "模拟原文",
    })
    assert response.status_code == 201
    quote_id = response.json()["id"]
    job = queue(client, quote_id)
    barrier = Barrier(2, timeout=10)

    def claim(_):
        barrier.wait()
        return claim_job(engine)

    with ThreadPoolExecutor(2) as pool:
        claimed = [row for row in pool.map(claim, range(2)) if row is not None]
    assert [row["id"] for row in claimed] == [job["id"]]
    finish_job(engine, claimed[0], error="模拟执行失败")
    assert details(client, quote_id, job["id"])["status"] == "failed"
