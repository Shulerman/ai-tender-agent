"""Add persistent EIS tender search queries."""

from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "e8f3a2c91d70"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tender_search_queries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("query", sa.String(length=500), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("query", name="uq_tender_search_queries_query"),
    )
    op.create_index(
        "ix_tender_search_queries_enabled",
        "tender_search_queries",
        ["enabled"],
    )


def downgrade() -> None:
    op.drop_index("ix_tender_search_queries_enabled", table_name="tender_search_queries")
    op.drop_table("tender_search_queries")
