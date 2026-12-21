from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "drafts", sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("requisition_id", sa.String().with_variant(sa.String(120), "mysql"), sa.ForeignKey("requisitions.id"), nullable=False),
        sa.Column("quote_id", sa.Integer(), sa.ForeignKey("quotes.id"), nullable=False),
        sa.Column("quote_version_id", sa.Integer(), sa.ForeignKey("quote_versions.id"), nullable=False),
        sa.Column("status", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )
    if op.get_context().dialect.name == "mysql":
        op.add_column("drafts", sa.Column(
            "pending_requisition_id", sa.String(120),
            sa.Computed("CASE WHEN status = 'pending' THEN requisition_id ELSE NULL END", persisted=True),
        ))
        op.create_index("uq_pending_draft_per_requisition", "drafts", ["pending_requisition_id"], unique=True)
    else:
        op.create_index("uq_pending_draft_per_requisition", "drafts", ["requisition_id"],
                        unique=True, sqlite_where=sa.text("status = 'pending'"))
    op.create_table(
        "submissions", sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("draft_id", sa.Integer(), sa.ForeignKey("drafts.id"), nullable=False),
        sa.Column("quote_version_id", sa.Integer(), sa.ForeignKey("quote_versions.id"), nullable=False),
        sa.Column("buyer", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("submitted_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )
    op.create_table(
        "decisions",
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("submissions.id"), primary_key=True),
        sa.Column("actor", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("decision", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        sa.Column("reason", sa.Text()), sa.Column("decided_at", sa.String().with_variant(sa.String(120), "mysql"), nullable=False),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    op.drop_table("decisions")
    op.drop_table("submissions")
    op.drop_index("uq_pending_draft_per_requisition", table_name="drafts")
    op.drop_table("drafts")
