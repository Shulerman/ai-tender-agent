"""Add EIS tender document registry and immutable versions."""

from alembic import op
import sqlalchemy as sa

revision = "c8d1e6f4a2b9"
down_revision = "a7c9e2f4b6d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eis_tender_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tender_id", sa.Integer(), nullable=True),
        sa.Column("tender_registry_number", sa.String(length=50), nullable=False),
        sa.Column("source_document_id", sa.String(length=255), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("document_url", sa.Text(), nullable=False),
        sa.Column("document_type", sa.String(length=100), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tender_id"], ["tenders.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tender_registry_number",
            "source_document_id",
            name="uq_eis_tender_document_source",
        ),
    )
    op.create_index("ix_eis_tender_documents_id", "eis_tender_documents", ["id"])
    op.create_index("ix_eis_tender_documents_tender_id", "eis_tender_documents", ["tender_id"])
    op.create_index(
        "ix_eis_tender_documents_registry_number",
        "eis_tender_documents",
        ["tender_registry_number"],
    )
    op.create_index(
        "ix_eis_tender_documents_source_document_id",
        "eis_tender_documents",
        ["source_document_id"],
    )
    op.create_index(
        "ix_eis_tender_documents_is_available",
        "eis_tender_documents",
        ["is_available"],
    )

    op.create_table(
        "eis_tender_document_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("eis_document_id", sa.Integer(), nullable=False),
        sa.Column("source_revision_id", sa.String(length=255), nullable=True),
        sa.Column("revision_url", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("file_path", sa.Text(), nullable=True),
        sa.Column("detected_extension", sa.String(length=10), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("download_status", sa.String(length=30), nullable=False),
        sa.Column("download_error", sa.Text(), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(), nullable=True),
        sa.Column("tender_document_id", sa.Integer(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["eis_document_id"],
            ["eis_tender_documents.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tender_document_id"],
            ["tender_documents.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_eis_tender_document_versions_id",
        "eis_tender_document_versions",
        ["id"],
    )
    op.create_index(
        "ix_eis_tender_document_versions_eis_document_id",
        "eis_tender_document_versions",
        ["eis_document_id"],
    )
    op.create_index(
        "ix_eis_tender_document_versions_content_hash",
        "eis_tender_document_versions",
        ["content_hash"],
    )
    op.create_index(
        "ix_eis_tender_document_versions_download_status",
        "eis_tender_document_versions",
        ["download_status"],
    )
    op.create_index(
        "ix_eis_tender_document_versions_tender_document_id",
        "eis_tender_document_versions",
        ["tender_document_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_eis_tender_document_versions_tender_document_id",
        table_name="eis_tender_document_versions",
    )
    op.drop_index(
        "ix_eis_tender_document_versions_download_status",
        table_name="eis_tender_document_versions",
    )
    op.drop_index(
        "ix_eis_tender_document_versions_content_hash",
        table_name="eis_tender_document_versions",
    )
    op.drop_index(
        "ix_eis_tender_document_versions_eis_document_id",
        table_name="eis_tender_document_versions",
    )
    op.drop_index(
        "ix_eis_tender_document_versions_id",
        table_name="eis_tender_document_versions",
    )
    op.drop_table("eis_tender_document_versions")

    op.drop_index(
        "ix_eis_tender_documents_is_available",
        table_name="eis_tender_documents",
    )
    op.drop_index(
        "ix_eis_tender_documents_source_document_id",
        table_name="eis_tender_documents",
    )
    op.drop_index(
        "ix_eis_tender_documents_registry_number",
        table_name="eis_tender_documents",
    )
    op.drop_index(
        "ix_eis_tender_documents_tender_id",
        table_name="eis_tender_documents",
    )
    op.drop_index("ix_eis_tender_documents_id", table_name="eis_tender_documents")
    op.drop_table("eis_tender_documents")