"""Add supplier delivery day type and start event.

Revision ID: d9e7a2b4c6f1
Revises: c8d1e6f4a2b9
"""
from alembic import op
import sqlalchemy as sa

revision = "d9e7a2b4c6f1"
down_revision = "c8d1e6f4a2b9"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("price_list_import_rows", "supplier_offers"):
        op.add_column(
            table,
            sa.Column(
                "delivery_time_day_type",
                sa.String(),
                nullable=False,
                server_default="не указано",
            ),
        )
        op.add_column(
            table,
            sa.Column(
                "delivery_start_event",
                sa.String(),
                nullable=False,
                server_default="не указано",
            ),
        )


def downgrade():
    for table in ("supplier_offers", "price_list_import_rows"):
        op.drop_column(table, "delivery_start_event")
        op.drop_column(table, "delivery_time_day_type")
