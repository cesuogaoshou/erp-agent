import os

from sqlalchemy import CheckConstraint, Column, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, MetaData, String, Table, Text, UniqueConstraint, create_engine, event, select
from sqlalchemy.engine import make_url

portable_text = String().with_variant(String(120), "mysql")

metadata = MetaData()
requisitions = Table(
    "requisitions", metadata, Column("id", portable_text, primary_key=True),
    Column("buyer", portable_text, nullable=False), Column("budget", Integer, nullable=False),
    Column("status", portable_text, nullable=False), Column("lines", JSON, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
quotes = Table(
    "quotes", metadata, Column("id", Integer, primary_key=True),
    Column("requisition_id", ForeignKey("requisitions.id"), nullable=False),
    Column("vendor", portable_text, nullable=False), UniqueConstraint("requisition_id", "vendor"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
messages = Table(
    "messages", metadata, Column("id", Integer, primary_key=True),
    Column("quote_id", ForeignKey("quotes.id"), nullable=False), Column("text", Text, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
versions = Table(
    "quote_versions", metadata, Column("id", Integer, primary_key=True),
    Column("quote_id", ForeignKey("quotes.id"), nullable=False),
    Column("buyer", portable_text, nullable=False), Column("payload", JSON, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
drafts = Table(
    "drafts", metadata, Column("id", Integer, primary_key=True),
    Column("requisition_id", ForeignKey("requisitions.id"), nullable=False),
    Column("quote_id", ForeignKey("quotes.id"), nullable=False),
    Column("quote_version_id", ForeignKey("quote_versions.id"), nullable=False),
    Column("status", portable_text, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
Index("uq_pending_draft_per_requisition", drafts.c.requisition_id, unique=True,
      sqlite_where=drafts.c.status == "pending").ddl_if(dialect="sqlite")
submissions = Table(
    "submissions", metadata, Column("id", Integer, primary_key=True),
    Column("draft_id", ForeignKey("drafts.id"), nullable=False),
    Column("quote_version_id", ForeignKey("quote_versions.id"), nullable=False),
    Column("buyer", portable_text, nullable=False), Column("submitted_at", portable_text, nullable=False),
    Column("snapshot", JSON, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
decisions = Table(
    "decisions", metadata, Column("submission_id", ForeignKey("submissions.id"), primary_key=True),
    Column("actor", portable_text, nullable=False), Column("decision", portable_text, nullable=False),
    Column("reason", Text), Column("decided_at", portable_text, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
receipts = Table(
    "receipts", metadata, Column("id", Integer, primary_key=True),
    Column("submission_id", ForeignKey("decisions.submission_id"), nullable=False),
    Column("receipt_ref", String(120), nullable=False),
    Column("line_id", String(120), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("recorded_at", portable_text, nullable=False),
    Column("buyer", portable_text, nullable=False),
    UniqueConstraint("submission_id", "receipt_ref", name="uq_receipt_reference"),
    CheckConstraint("quantity > 0", name="ck_receipt_positive_quantity"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)
warehouse_movements = Table(
    "warehouse_movements", metadata, Column("id", Integer, primary_key=True),
    Column("submission_id", Integer, ForeignKey("decisions.submission_id"), nullable=False),
    Column("kind", String(3), nullable=False),
    Column("reference", String(120), nullable=False),
    Column("receipt_ref", String(120)),
    Column("line_id", String(120), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("recipient", String(120)),
    Column("recorded_at", portable_text, nullable=False),
    Column("actor", portable_text, nullable=False),
    ForeignKeyConstraint(["submission_id", "receipt_ref"], ["receipts.submission_id", "receipts.receipt_ref"]),
    UniqueConstraint("submission_id", "kind", "reference", name="uq_warehouse_movement_reference"),
    CheckConstraint("quantity > 0", name="ck_warehouse_positive_quantity"),
    CheckConstraint(
        "(kind = 'in' AND receipt_ref IS NOT NULL AND receipt_ref = reference AND recipient IS NULL) OR "
        "(kind = 'out' AND receipt_ref IS NULL AND recipient IS NOT NULL)",
        name="ck_warehouse_movement_direction",
    ),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)


warehouse_issue_adjustments = Table(
    "warehouse_issue_adjustments", metadata, Column("id", Integer, primary_key=True),
    Column("submission_id", Integer, ForeignKey("decisions.submission_id"), nullable=False),
    Column("issue_id", Integer, ForeignKey("warehouse_movements.id"), nullable=False),
    Column("adjustment_ref", String(120), nullable=False),
    Column("kind", String(6), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("reason", String(120), nullable=False),
    Column("recorded_at", portable_text, nullable=False),
    Column("actor", portable_text, nullable=False),
    UniqueConstraint("submission_id", "adjustment_ref", name="uq_warehouse_adjustment_reference"),
    CheckConstraint("quantity > 0", name="ck_warehouse_adjustment_positive_quantity"),
    CheckConstraint("kind IN ('return', 'void')", name="ck_warehouse_adjustment_kind"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)


supplier_exceptions = Table(
    "supplier_exceptions", metadata, Column("id", Integer, primary_key=True),
    Column("submission_id", Integer, ForeignKey("decisions.submission_id"), nullable=False),
    Column("exception_ref", String(120), nullable=False),
    Column("line_id", String(120), nullable=False),
    Column("kind", String(8), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("note", String(120), nullable=False),
    Column("receipt_watermark", Integer, nullable=False),
    Column("recorded_at", portable_text, nullable=False),
    Column("actor", portable_text, nullable=False),
    UniqueConstraint("submission_id", "exception_ref", name="uq_supplier_exception_reference"),
    CheckConstraint("quantity > 0", name="ck_supplier_exception_positive_quantity"),
    CheckConstraint("kind IN ('shortage', 'damage')", name="ck_supplier_exception_kind"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)

supplier_replacements = Table(
    "supplier_replacements", metadata,
    Column("receipt_id", Integer, ForeignKey("receipts.id"), primary_key=True),
    Column("exception_id", Integer, ForeignKey("supplier_exceptions.id"), nullable=False),
    Column("recorded_at", portable_text, nullable=False),
    Column("actor", portable_text, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)

prefill_jobs = Table(
    "prefill_jobs", metadata,
    Column("id", Integer, primary_key=True),
    Column("quote_id", Integer, ForeignKey("quotes.id"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("snapshot", JSON, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("lease_until", Integer),
    Column("claim_token", String(32)),
    Column("result", JSON),
    Column("error", String(200)),
    CheckConstraint("status IN ('queued','running','succeeded','failed')", name="ck_prefill_job_status"),
    Index("ix_prefill_jobs_quote_id_id", "quote_id", "id"),
    Index("ix_prefill_jobs_status_lease", "status", "lease_until", "id"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)


accounts = Table(
    "accounts", metadata,
    Column("id", String(120), primary_key=True),
    Column("role", String(16), nullable=False),
    Column("password_hash", String(192), nullable=False),
    CheckConstraint("role IN ('buyer','approver','warehouse')", name="ck_account_role"),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)

activity_memberships = Table(
    "activity_memberships", metadata,
    Column("account_id", String(120), ForeignKey("accounts.id"), primary_key=True),
    Column("requisition_id", portable_text, ForeignKey("requisitions.id"), primary_key=True),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)

account_sessions = Table(
    "account_sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("account_id", String(120), ForeignKey("accounts.id"), nullable=False),
    Column("expires_at", Integer, nullable=False),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
)


def commit_write(connection):
    try:
        connection.commit()
    except Exception:
        # SQLite can leave the underlying transaction open after a failed commit.
        connection.invalidate()
        raise


def database_url():
    return os.getenv("ERP_DATABASE_URL") or "sqlite:///campus.db"


def begin_read(connection):
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN")


def lock_requisition(connection, req_id):
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        connection.scalar(select(requisitions.c.id).where(requisitions.c.id == req_id).with_for_update())


def database(url):
    url = make_url(url)
    if url.get_backend_name() == "mysql":
        url = url.update_query_dict({"charset": "utf8mb4"})
        return create_engine(url, pool_pre_ping=True, isolation_level="REPEATABLE READ", hide_parameters=True)
    engine = create_engine(url, hide_parameters=True)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine
