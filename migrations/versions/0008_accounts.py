from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
TABLE_OPTIONS = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")


def upgrade():
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("password_hash", sa.String(192), nullable=False),
        sa.CheckConstraint("role IN ('buyer','approver','warehouse')", name="ck_account_role"),
        **TABLE_OPTIONS,
    )
    op.create_table(
        "activity_memberships",
        sa.Column("account_id", sa.String(120), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("requisition_id", sa.String().with_variant(sa.String(120), "mysql"),
                  sa.ForeignKey("requisitions.id"), primary_key=True),
        **TABLE_OPTIONS,
    )
    op.create_table(
        "account_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.String(120), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        **TABLE_OPTIONS,
    )


def downgrade():
    op.drop_table("account_sessions")
    op.drop_table("activity_memberships")
    op.drop_table("accounts")
