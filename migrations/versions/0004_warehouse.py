from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table(
        "warehouse_movements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("decisions.submission_id"), nullable=False),
        sa.Column("kind", sa.String(3), nullable=False),
        sa.Column("reference", sa.String(120), nullable=False),
        sa.Column("receipt_ref", sa.String(120)),
        sa.Column("line_id", sa.String(120), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("recipient", sa.String(120)),
        sa.Column("recorded_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("actor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.ForeignKeyConstraint(["submission_id", "receipt_ref"], ["receipts.submission_id", "receipts.receipt_ref"]),
        sa.UniqueConstraint("submission_id", "kind", "reference", name="uq_warehouse_movement_reference"),
        sa.CheckConstraint("quantity > 0", name="ck_warehouse_positive_quantity"),
        sa.CheckConstraint(
            "(kind = 'in' AND receipt_ref IS NOT NULL AND receipt_ref = reference AND recipient IS NULL) OR "
            "(kind = 'out' AND receipt_ref IS NULL AND recipient IS NOT NULL)",
            name="ck_warehouse_movement_direction",
        ),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    op.drop_table("warehouse_movements")
