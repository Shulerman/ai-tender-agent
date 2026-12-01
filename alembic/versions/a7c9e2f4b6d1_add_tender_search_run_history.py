"""Add persistent EIS tender search run history."""

from alembic import op
import sqlalchemy as sa

revision = "a7c9e2f4b6d1"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tender_search_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("triggered_by", sa.String(length=20), nullable=False),
        sa.Column("queries_total", sa.Integer(), nullable=False),
        sa.Column("queries_succeeded", sa.Integer(), nullable=False),
        sa.Column("queries_failed", sa.Integer(), nullable=False),
        sa.Column("found", sa.Integer(), nullable=False),
        sa.Column("created", sa.Integer(), nullable=False),
        sa.Column("updated", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_tender_search_runs_id",
        "tender_search_runs",
        ["id"],
    )

    op.create_table(
        "tender_search_run_queries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("search_query_id", sa.Integer(), nullable=True),
        sa.Column("query_text", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("found", sa.Integer(), nullable=False),
        sa.Column("created", sa.Integer(), nullable=False),
        sa.Column("updated", sa.Integer(), nullable=False),
        sa.Column("error_type", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["tender_search_runs.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["search_query_id"],
            ["tender_search_queries.id"],
            ondelete="SET NULL",
        ),
    )
    op.create_index(
        "ix_tender_search_run_queries_id",
        "tender_search_run_queries",
        ["id"],
    )
    op.create_index(
        "ix_tender_search_run_queries_run_id",
        "tender_search_run_queries",
        ["run_id"],
    )
    op.create_index(
        "ix_tender_search_run_queries_search_query_id",
        "tender_search_run_queries",
        ["search_query_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tender_search_run_queries_search_query_id",
        table_name="tender_search_run_queries",
    )
    op.drop_index(
        "ix_tender_search_run_queries_run_id",
        table_name="tender_search_run_queries",
    )
    op.drop_index(
        "ix_tender_search_run_queries_id",
        table_name="tender_search_run_queries",
    )
    op.drop_table("tender_search_run_queries")
    op.drop_index(
        "ix_tender_search_runs_id",
        table_name="tender_search_runs",
    )
    op.drop_table("tender_search_runs")
