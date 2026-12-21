from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    op.create_table(
        "warehouse_issue_adjustments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("decisions.submission_id"), nullable=False),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("warehouse_movements.id"), nullable=False),
        sa.Column("adjustment_ref", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(6), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(120), nullable=False),
        sa.Column("recorded_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("actor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.UniqueConstraint("submission_id", "adjustment_ref", name="uq_warehouse_adjustment_reference"),
        sa.CheckConstraint("quantity > 0", name="ck_warehouse_adjustment_positive_quantity"),
        sa.CheckConstraint("kind IN ('return', 'void')", name="ck_warehouse_adjustment_kind"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    op.drop_table("warehouse_issue_adjustments")
