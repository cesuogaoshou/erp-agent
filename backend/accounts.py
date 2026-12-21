import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select

from backend.storage import (
    account_sessions, accounts, activity_memberships, commit_write, database, database_url,
    lock_requisition, requisitions,
)


SESSION_SECONDS = 8 * 60 * 60
ROLES = ("buyer", "approver", "warehouse")
BOOTSTRAP_ACCOUNTS = {f"{role}-{group}": (role, req_id)
                      for group, req_id in (("a", "REQ-001"), ("b", "REQ-002")) for role in ROLES}
TITLES = {"REQ-001": "校园比赛物料采购", "REQ-002": "社团活动物料采购"}


class Actor(str):
    def __new__(cls, account_id, role):
        actor = super().__new__(cls, account_id)
        actor.role = role
        return actor


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


def _derive(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2)


def _hash_password(password):
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_derive(password, salt).hex()}"


def _matches(password, password_hash):
    salt, _, expected = password_hash.partition(":")
    return hmac.compare_digest(_derive(password, bytes.fromhex(salt)).hex(), expected)


DUMMY_HASH = "0" * 32 + ":" + "0" * 128


def _session_key(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def authenticate(connection, token):
    if not token or len(token) > 128:
        return None
    row = connection.execute(select(accounts.c.id, accounts.c.role).join(
        account_sessions, account_sessions.c.account_id == accounts.c.id
    ).where(account_sessions.c.token_hash == _session_key(token),
            account_sessions.c.expires_at > int(time.time()))).one_or_none()
    return Actor(row.id, row.role) if row else None


def has_access(connection, actor, req_id):
    return connection.scalar(select(activity_memberships.c.account_id).where(
        activity_memberships.c.account_id == str(actor),
        activity_memberships.c.requisition_id == req_id,
    )) is not None


def _actor_body(actor):
    return {"id": str(actor), "role": actor.role}


class LoginRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redact_validation_error(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": {
                    "code": "invalid_login_request", "message": "请检查账号和密码格式。",
                }})

        return redact_validation_error


def register_accounts(app, transaction, identity, error, demo_mode):
    @app.get("/api/auth/config")
    def auth_config():
        return {"demo_mode": demo_mode}

    login_router = APIRouter(route_class=LoginRoute)

    @login_router.post("/api/auth/login")
    def login(data: LoginIn, response: Response, connection=Depends(transaction)):
        if demo_mode:
            raise error(404, "account_mode_required", "当前使用本地演示身份。")
        row = connection.execute(select(accounts).where(accounts.c.id == data.username)).mappings().one_or_none()
        if not _matches(data.password, row["password_hash"] if row else DUMMY_HASH) or row is None:
            raise error(401, "invalid_credentials", "账号或密码不正确。")

        token = secrets.token_urlsafe(32)
        now = int(time.time())
        connection.execute(account_sessions.insert().values(
            token_hash=_session_key(token), account_id=row["id"], expires_at=now + SESSION_SECONDS,
        ))
        commit_write(connection)
        response.headers["Cache-Control"] = "no-store"
        return {"token": token, "actor": _actor_body(Actor(row["id"], row["role"]))}

    app.include_router(login_router)

    @app.get("/api/auth/me")
    def session_actor(actor: Actor = Depends(identity)):
        return {"actor": _actor_body(actor)}

    @app.post("/api/auth/logout")
    def logout(actor: Actor = Depends(identity), authorization: Annotated[str | None, Header()] = None,
               connection=Depends(transaction)):
        if not demo_mode:
            _, _, token = (authorization or "").partition(" ")
            connection.execute(account_sessions.delete().where(
                account_sessions.c.token_hash == _session_key(token),
                account_sessions.c.account_id == str(actor),
            ))
            commit_write(connection)
        return {"logged_out": True}

    @app.get("/api/activities")
    def activities(actor: Actor = Depends(identity), connection=Depends(transaction)):
        if demo_mode:
            ids = ["REQ-001"]
        else:
            ids = connection.scalars(select(activity_memberships.c.requisition_id).where(
                activity_memberships.c.account_id == str(actor),
            ).order_by(activity_memberships.c.requisition_id))
        return {"activities": [{"id": req_id, "title": TITLES.get(req_id, req_id)} for req_id in ids]}


def bootstrap(engine, passwords):
    """Install the sample access groups in an explicitly selected database."""
    if passwords is not None and (
        not isinstance(passwords, dict) or set(passwords) != set(BOOTSTRAP_ACCOUNTS)
        or any(not isinstance(p, str) or not 12 <= len(p) <= 256 for p in passwords.values())
        or len(set(passwords.values())) != len(BOOTSTRAP_ACCOUNTS)
    ):
        raise ValueError("Bootstrap requires six distinct passwords of 12 to 256 characters.")
    with engine.connect() as connection:
        lock_requisition(connection, "REQ-001")
        first = connection.execute(select(requisitions).where(
            requisitions.c.id == "REQ-001",
        )).mappings().one_or_none()
        second = connection.execute(select(requisitions.c.buyer).where(requisitions.c.id == "REQ-002")).scalar()
        if first is None or first["buyer"] not in {"campus-buyer", "buyer-a"}:
            raise ValueError("Expected a seeded sample REQ-001 with its original or provisioned owner.")
        if second is not None and second != "buyer-b":
            raise ValueError("REQ-002 already belongs to another owner.")
        saved = dict(connection.execute(select(accounts.c.id, accounts.c.role)).all())
        memberships = set(connection.execute(select(
            activity_memberships.c.account_id, activity_memberships.c.requisition_id,
        )).all())
        if any(account_id in saved and saved[account_id] != role
               for account_id, (role, _) in BOOTSTRAP_ACCOUNTS.items()):
            raise ValueError("Existing bootstrap account has an unexpected role.")
        complete = (
            first["buyer"] == "buyer-a" and second == "buyer-b"
            and all(account_id in saved and (account_id, req_id) in memberships
                    for account_id, (_, req_id) in BOOTSTRAP_ACCOUNTS.items())
        )
        if complete:
            return
        if passwords is None:
            raise ValueError("Set ERP_ACCOUNT_BOOTSTRAP_PASSWORDS before first account initialization.")
        if first["buyer"] == "campus-buyer":
            connection.execute(requisitions.update().where(requisitions.c.id == "REQ-001").values(buyer="buyer-a"))
        if second is None:
            connection.execute(requisitions.insert().values(**{
                **first, "id": "REQ-002", "buyer": "buyer-b", "status": "open",
            }))
        for account_id, (role, req_id) in BOOTSTRAP_ACCOUNTS.items():
            if account_id not in saved:
                connection.execute(accounts.insert().values(
                    id=account_id, role=role, password_hash=_hash_password(passwords[account_id]),
                ))
            if (account_id, req_id) not in memberships:
                connection.execute(activity_memberships.insert().values(account_id=account_id, requisition_id=req_id))
        commit_write(connection)


def main():
    url = os.getenv("ERP_DATABASE_URL")
    if not url:
        raise SystemExit("Set ERP_DATABASE_URL explicitly before account initialization.")
    value = os.getenv("ERP_ACCOUNT_BOOTSTRAP_PASSWORDS")
    try:
        passwords = json.loads(value) if value else None
    except ValueError:
        raise SystemExit("ERP_ACCOUNT_BOOTSTRAP_PASSWORDS must be a JSON object.") from None
    engine = database(database_url())
    try:
        bootstrap(engine, passwords)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
