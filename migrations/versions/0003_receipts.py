from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table(
        "receipts", sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("decisions.submission_id"), nullable=False),
        sa.Column("receipt_ref", sa.String(120), nullable=False),
        sa.Column("line_id", sa.String(120), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("buyer", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.UniqueConstraint("submission_id", "receipt_ref", name="uq_receipt_reference"),
        sa.CheckConstraint("quantity > 0", name="ck_receipt_positive_quantity"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    op.drop_table("receipts")
