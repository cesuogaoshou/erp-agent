import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Connection, select
from sqlalchemy.exc import OperationalError

from backend.evaluation import FIELDS, QuoteVersion, evaluate
from backend.accounts import Actor, authenticate, has_access, register_accounts
from backend.delivery_impact import (
    ImpactIn, ImpactInputError, SCENARIOS, calculate_impact, sample_commitments,
)
from backend.delivery_extraction import ExtractIn, extract_delivery
from backend.prefill import ModelUnavailable, field_review, suggest
from backend.prefill_jobs import current_job, register as register_prefill_jobs
from backend.prefill_limit import PrefillLimit
from backend.approvals import invalidate_on_change, latest_confirmed, lock_parent_requisition, register
from backend.fulfillment import register as register_fulfillment
from backend.warehouse import register as register_warehouse
from backend.supplier_exceptions import register as register_supplier_exceptions
from backend.storage import (
    begin_read, commit_write, database, database_url, lock_requisition, messages, quotes, requisitions, versions,
)

DEMO_ROLES = {"campus-buyer": "buyer", "campus-approver": "approver", "campus-warehouse": "warehouse"}
MessageText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: MessageText


class QuoteIn(MessageIn):
    vendor: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class PrefillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["rule", "model"]


class QuoteVersionIn(QuoteVersion):
    prefill_job_id: Annotated[int, Field(strict=True, gt=0)] | None = None


def error(status, code, message):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def require_buyer(actor, req):
    if actor.role != "buyer" or req["buyer"] != actor:
        raise error(403, "buyer_required", "只有该请购单的采购员可以录入报价。")
    if req["status"] != "open":
        raise error(409, "requisition_closed", "请购单已结束。")


def validate_sources(connection, req, quote_id, payload):
    if set(payload.lines) - {line["id"] for line in req["lines"]}:
        raise error(422, "invalid_line", "报价行需对应本请购单的物料。")
    allowed = set(connection.scalars(select(messages.c.id).where(messages.c.quote_id == quote_id)))
    source_ids = {source for line in payload.lines.values() for source in line.sources.values()}
    if payload.freight_source is not None:
        source_ids.add(payload.freight_source)
    if not source_ids <= allowed:
        raise error(422, "invalid_source", "报价依据须来自同一商家报价。")
    if payload.confirmed:
        for line in payload.lines.values():
            if any(getattr(line, field) is not None and field not in line.sources for field in FIELDS):
                raise error(422, "source_required", "已核对字段须关联原始报价。")
        if payload.freight is not None and payload.freight_source is None:
            raise error(422, "source_required", "已核对运费须关联原始报价。")


def create_app(url=None, *, auth_mode=None):
    mode = auth_mode if auth_mode is not None else os.getenv("ERP_AUTH_MODE", "demo")
    if mode not in {"demo", "accounts"}:
        raise ValueError("ERP_AUTH_MODE must be demo or accounts")
    demo_mode = mode == "demo"
    engine = database(database_url() if url is None else url)
    limiter = PrefillLimit.from_environment()

    def identity(authorization: Annotated[str | None, Header()] = None) -> Actor:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() == "bearer" and token:
            if demo_mode:
                if token in DEMO_ROLES:
                    return Actor(token, DEMO_ROLES[token])
            else:
                with engine.connect() as connection:
                    actor = authenticate(connection, token)
                if actor is not None and actor not in DEMO_ROLES:
                    return actor
        message = "请选择有效的本地演示身份。" if demo_mode else "请登录后继续。"
        raise error(401, "identity_required", message)

    def read_requisition(connection, req_id, actor, *, unavailable=None):
        if demo_mode or has_access(connection, actor, req_id):
            req = connection.execute(select(requisitions).where(
                requisitions.c.id == req_id,
            )).mappings().one_or_none()
            if req is not None:
                return req
        if unavailable is not None:
            raise unavailable
        raise error(404, "requisition_not_found", "未找到请购单。")

    def editable_quote(connection, quote_id, actor):
        unavailable = error(404, "quote_not_found", "未找到报价。")
        quote = connection.execute(select(quotes).where(quotes.c.id == quote_id)).mappings().one_or_none()
        if quote is None:
            raise unavailable
        req = read_requisition(connection, quote["requisition_id"], actor, unavailable=unavailable)
        require_buyer(actor, req)
        return req

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if limiter is not None:
                limiter.client.close()
            engine.dispose()

    app = FastAPI(title="校园采购样板", lifespan=lifespan)

    @app.exception_handler(OperationalError)
    async def handle_database_error(_request, exc):
        code = getattr(exc.orig, "sqlite_errorcode", None)
        sqlite_busy = code is not None and (code & 0xFF) in {SQLITE_BUSY, SQLITE_LOCKED}
        mysql_busy = engine.dialect.name == "mysql" and exc.orig.args[:1] in {(1205,), (1213,)}
        if not (sqlite_busy or mysql_busy):
            return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
        problem = error(503, "database_busy", "数据库暂忙，本次操作未完成。请核对后重试。")
        return JSONResponse(status_code=problem.status_code, content={"detail": problem.detail})

    def transaction() -> Iterator[Connection]:
        with engine.connect() as connection:
            yield connection

    @app.get("/api/health/ready")
    def readiness(connection=Depends(transaction)):
        connection.execute(select(requisitions.c.id).limit(1)).close()
        return {"status": "ready"}

    @app.get("/api/requisitions/{req_id}")
    def requisition(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        req = read_requisition(connection, req_id, actor)
        return {key: req[key] for key in ("id", "budget", "status", "lines")}

    def impact_requisition(connection, req_id, actor):
        req = read_requisition(connection, req_id, actor)
        if req_id != "REQ-001":
            raise error(404, "impact_snapshot_not_found", "该请购单暂无演示供给快照。")
        return req

    @app.get("/api/requisitions/{req_id}/delivery-impact/scenarios")
    def impact_scenarios(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        impact_requisition(connection, req_id, actor)
        return {"scenarios": SCENARIOS, "commitments": sample_commitments()}

    @app.post("/api/requisitions/{req_id}/delivery-impact")
    def delivery_impact(req_id: str, data: ImpactIn, actor: str = Depends(identity), connection=Depends(transaction)):
        req = impact_requisition(connection, req_id, actor)
        try:
            return {"scenario": data.scenario, "lines": calculate_impact(req["lines"], data)}
        except ImpactInputError as exc:
            raise error(422, exc.code, str(exc)) from None

    @app.post("/api/requisitions/{req_id}/delivery-impact/extract")
    def delivery_extract(req_id: str, data: ExtractIn, actor: str = Depends(identity)):
        if limiter is not None and data.method == "model":
            raise error(409, "delivery_model_unavailable", "此部署的交期提取使用规则。")
        with engine.connect() as connection:
            req = impact_requisition(connection, req_id, actor)
            lines = req["lines"]
        try:
            return extract_delivery(lines, data.text, data.method, expanded_rule=True)
        except ModelUnavailable as exc:
            raise error(503, "model_unavailable", str(exc)) from None

    @app.post("/api/requisitions/{req_id}/quotes", status_code=201)
    def add_quote(req_id: str, data: QuoteIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_requisition(connection, req_id)
        require_buyer(actor, read_requisition(connection, req_id, actor))
        existing = connection.scalar(select(quotes.c.id).where(
            quotes.c.requisition_id == req_id, quotes.c.vendor == data.vendor,
        ))
        if existing is not None:
            raise error(409, "duplicate_vendor", "该商家已有报价，请追加消息。")
        quote_id = connection.execute(quotes.insert().values(
            requisition_id=req_id, vendor=data.vendor,
        )).inserted_primary_key[0]
        message = connection.execute(messages.insert().values(quote_id=quote_id, text=data.message))
        commit_write(connection)
        return {"id": quote_id, "message_id": message.inserted_primary_key[0], "status": "needs_confirmation"}

    @app.post("/api/quotes/{quote_id}/messages", status_code=201)
    def add_message(quote_id: int, data: MessageIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, quotes, quote_id)
        editable_quote(connection, quote_id, actor)
        message = connection.execute(messages.insert().values(quote_id=quote_id, text=data.message))
        commit_write(connection)
        return {"message_id": message.inserted_primary_key[0]}

    @app.post("/api/quotes/{quote_id}/versions", status_code=201)
    def add_version(quote_id: int, data: QuoteVersionIn, actor: str = Depends(identity), connection=Depends(transaction)):
        lock_parent_requisition(connection, quotes, quote_id)
        req = editable_quote(connection, quote_id, actor)
        if data.prefill_job_id is not None and not current_job(connection, quote_id, data.prefill_job_id):
            raise error(409, "prefill_job_stale", "预填结果已过期，请重新核对报价。")
        version = QuoteVersion.model_validate(data.model_dump(exclude={"prefill_job_id"}))
        validate_sources(connection, req, quote_id, version)
        previous = latest_confirmed(connection, quote_id)
        result = connection.execute(versions.insert().values(
            quote_id=quote_id, buyer=actor, payload=version.model_dump(mode="json")))
        invalidate_on_change(connection, quote_id, previous, version)
        response = {"version_id": result.inserted_primary_key[0], **evaluate(req, version)}
        commit_write(connection)
        return response

    @app.post("/api/quotes/{quote_id}/prefill")
    def prefill(quote_id: int, data: PrefillIn, actor: str = Depends(identity)):
        with engine.begin() as connection:
            begin_read(connection)
            req = editable_quote(connection, quote_id, actor)
            if limiter is not None and data.method == "model":
                raise error(409, "prefill_background_required", "请通过模型预填任务提交。")
            baseline = latest_confirmed(connection, quote_id)
            raw = [dict(row) for row in connection.execute(
                select(messages.c.id, messages.c.text).where(messages.c.quote_id == quote_id)
                .order_by(messages.c.id)
            ).mappings()]
        if sum(len(message["text"]) for message in raw) > 32000:
            raise error(422, "prefill_input_too_large", "报价原文过长，请继续人工核对。")
        try:
            return field_review(suggest(req["lines"], raw, data.method), baseline)
        except ModelUnavailable as exc:
            raise error(503, "model_unavailable", str(exc)) from None

    @app.get("/api/requisitions/{req_id}/evaluations")
    def evaluations(req_id: str, actor: str = Depends(identity), connection=Depends(transaction)):
        begin_read(connection)
        req = read_requisition(connection, req_id, actor)
        result = []
        for quote in connection.execute(select(quotes).where(
            quotes.c.requisition_id == req_id).order_by(quotes.c.id)).mappings():
            quote_id = quote["id"]
            latest = connection.execute(select(versions).where(
                versions.c.quote_id == quote_id).order_by(versions.c.id.desc()).limit(1)).mappings().one_or_none()
            raw = connection.execute(select(messages.c.id, messages.c.text).where(
                messages.c.quote_id == quote_id).order_by(messages.c.id)).mappings()
            payload = QuoteVersion(lines={}) if latest is None else QuoteVersion.model_validate(latest["payload"])
            confirmed = latest_confirmed(connection, quote_id)
            result.append({
                "id": quote_id, "vendor": quote["vendor"],
                "version_id": latest["id"] if latest else None,
                "latest_confirmed_version_id": confirmed["id"] if confirmed else None,
                "confirmed_evaluation": (
                    evaluate(req, QuoteVersion.model_validate(confirmed["payload"])) if confirmed else None
                ),
                "messages": [dict(message) for message in raw], **evaluate(req, payload),
            })
        return result

    register_accounts(app, transaction, identity, error, demo_mode)
    register(app, transaction, identity, read_requisition, require_buyer, error)
    register_fulfillment(app, transaction, identity, read_requisition, error)
    register_warehouse(app, transaction, identity, read_requisition, error)
    register_supplier_exceptions(app, transaction, identity, read_requisition, error)
    register_prefill_jobs(app, transaction, identity, editable_quote, error, limiter)
    return app


app = create_app()
