from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None


def upgrade():
    op.create_table("requisitions",
                    sa.Column("id", sa.String().with_variant(sa.String(120), "mysql"), primary_key=True),
                    sa.Column("buyer", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
                    sa.Column("budget", sa.Integer(), nullable=False),
                    sa.Column("status", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
                    sa.Column("lines", sa.JSON(), nullable=False),
                    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table("quotes",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("requisition_id", sa.String().with_variant(sa.String(120), "mysql"), sa.ForeignKey("requisitions.id"), nullable=False),
                    sa.Column("vendor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
                    sa.UniqueConstraint("requisition_id", "vendor"),
                    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table("messages",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("quote_id", sa.Integer(), sa.ForeignKey("quotes.id"), nullable=False),
                    sa.Column("text", sa.Text(), nullable=False),
                    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table("quote_versions",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("quote_id", sa.Integer(), sa.ForeignKey("quotes.id"), nullable=False),
                    sa.Column("buyer", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
                    sa.Column("payload", sa.JSON(), nullable=False),
                    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")


def downgrade():
    for table in ("quote_versions", "messages", "quotes", "requisitions"):
        op.drop_table(table)
