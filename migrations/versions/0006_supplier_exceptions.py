from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    op.create_table(
        "supplier_exceptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("decisions.submission_id"), nullable=False),
        sa.Column("exception_ref", sa.String(120), nullable=False),
        sa.Column("line_id", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(120), nullable=False),
        sa.Column("receipt_watermark", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("actor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.UniqueConstraint("submission_id", "exception_ref", name="uq_supplier_exception_reference"),
        sa.CheckConstraint("quantity > 0", name="ck_supplier_exception_positive_quantity"),
        sa.CheckConstraint("kind IN ('shortage', 'damage')", name="ck_supplier_exception_kind"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )
    op.create_table(
        "supplier_replacements",
        sa.Column("receipt_id", sa.Integer(), sa.ForeignKey("receipts.id"), primary_key=True),
        sa.Column("exception_id", sa.Integer(), sa.ForeignKey("supplier_exceptions.id"), nullable=False),
        sa.Column("recorded_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("actor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    op.drop_table("supplier_replacements")
    op.drop_table("supplier_exceptions")
