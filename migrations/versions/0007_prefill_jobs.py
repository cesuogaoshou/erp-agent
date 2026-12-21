from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"


def upgrade():
    op.create_table(
        "prefill_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("quote_id", sa.Integer(), sa.ForeignKey("quotes.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.Integer()),
        sa.Column("claim_token", sa.String(32)),
        sa.Column("result", sa.JSON()),
        sa.Column("error", sa.String(200)),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed')", name="ck_prefill_job_status"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )
    op.create_index("ix_prefill_jobs_quote_id_id", "prefill_jobs", ["quote_id", "id"])
    op.create_index("ix_prefill_jobs_status_lease", "prefill_jobs", ["status", "lease_until", "id"])


def downgrade():
    op.drop_table("prefill_jobs")
