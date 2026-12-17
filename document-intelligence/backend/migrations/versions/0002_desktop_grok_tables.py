"""Add Windows desktop, Grok telemetry, conversations, settings, and SQLite FTS5 tables.

Revision ID: 0002_desktop_grok_tables
Revises: 0001_initial_schema
Create Date: 2026-12-16 12:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_desktop_grok_tables"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _uuid_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.UUID(as_uuid=True)
    return sa.CHAR(36)


def _jsonb_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.JSONB(astext_type=sa.Text())
    return sa.JSON()


def _uuid_array_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.ARRAY(postgresql.UUID(as_uuid=True))
    return sa.JSON()


def upgrade() -> None:
    is_pg = _is_postgresql()

    now_default = sa.text("NOW()") if is_pg else sa.text("CURRENT_TIMESTAMP")
    empty_json_default = sa.text("'{}'::jsonb") if is_pg else sa.text("'{}'")
    empty_json_list_default = sa.text("'[]'::jsonb") if is_pg else sa.text("'[]'")
    empty_uuid_array_default = sa.text("'{}'::uuid[]") if is_pg else sa.text("'[]'")
    false_default = sa.text("false") if is_pg else sa.text("0")

    # 15. ai_remote_files
    op.create_table(
        "ai_remote_files",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="grok"),
        sa.Column("remote_file_id", sa.String(length=255), nullable=False),
        sa.Column(
            "upload_strategy",
            sa.String(length=32),
            nullable=False,
            server_default="FILES_API",
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ACTIVE"),
        sa.Column("byte_size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_ai_remote_files"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_ai_remote_files_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
            name="fk_ai_remote_files_document",
        ),
        sa.CheckConstraint(
            "upload_strategy IN ('FILES_API', 'EXTRACTED_TEXT', 'VISION')",
            name="ck_ai_remote_files_upload_strategy",
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'DELETED', 'EXPIRED', 'DELETE_FAILED')",
            name="ck_ai_remote_files_status",
        ),
        sa.CheckConstraint("byte_size >= 0", name="ck_ai_remote_files_byte_size_nonneg"),
    )
    op.create_index(
        "ix_ai_remote_files_remote_file_id",
        "ai_remote_files",
        ["remote_file_id"],
    )
    op.create_index(
        "ix_ai_remote_files_doc_status",
        "ai_remote_files",
        ["document_id", "status"],
    )

    # 16. ai_usage_logs
    op.create_table(
        "ai_usage_logs",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=True),
        sa.Column("document_id", _uuid_type(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="grok"),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="SUCCESS"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_usage_logs"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="SET NULL",
            name="fk_ai_usage_logs_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="SET NULL",
            name="fk_ai_usage_logs_document",
        ),
        sa.CheckConstraint(
            "operation IN ('TEST_CONNECTION', 'SUMMARY', 'QA', 'MULTI_DOC_QA', 'COMPARE', 'CONTRADICTIONS', 'OCR_VISION')",
            name="ck_ai_usage_logs_operation",
        ),
        sa.CheckConstraint(
            "status IN ('SUCCESS', 'ERROR')",
            name="ck_ai_usage_logs_status",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND cached_tokens >= 0 AND output_tokens >= 0 AND reasoning_tokens >= 0 AND total_tokens >= 0",
            name="ck_ai_usage_logs_tokens_nonneg",
        ),
    )
    op.create_index(
        "ix_ai_usage_logs_ws_created_at",
        "ai_usage_logs",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_ai_usage_logs_doc_created_at",
        "ai_usage_logs",
        ["document_id", "created_at"],
    )

    # 17. conversations
    op.create_table(
        "conversations",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column(
            "scope_type", sa.String(length=32), nullable=False, server_default="DOCUMENT"
        ),
        sa.Column(
            "document_ids",
            _uuid_array_type(),
            nullable=False,
            server_default=empty_uuid_array_default,
        ),
        sa.Column(
            "title",
            sa.String(length=255),
            nullable=False,
            server_default="New Conversation",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_conversations_workspace",
        ),
        sa.CheckConstraint(
            "scope_type IN ('DOCUMENT', 'MULTI_DOCUMENT')",
            name="ck_conversations_scope_type",
        ),
    )
    op.create_index(
        "ix_conversations_ws_updated_at",
        "conversations",
        ["workspace_id", "updated_at"],
    )

    # 18. conversation_messages
    op.create_table(
        "conversation_messages",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("conversation_id", _uuid_type(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "insufficient_evidence",
            sa.Boolean(),
            nullable=False,
            server_default=false_default,
        ),
        sa.Column(
            "citations",
            _jsonb_type(),
            nullable=False,
            server_default=empty_json_list_default,
        ),
        sa.Column(
            "usage",
            _jsonb_type(),
            nullable=False,
            server_default=empty_json_default,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversation_messages"),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            ondelete="CASCADE",
            name="fk_conversation_messages_conversation",
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_conversation_messages_role",
        ),
    )
    op.create_index(
        "ix_conversation_messages_conv_created_at",
        "conversation_messages",
        ["conversation_id", "created_at"],
    )

    # 19. app_settings
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column(
            "value",
            _jsonb_type(),
            nullable=False,
            server_default=empty_json_default,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now_default,
        ),
        sa.PrimaryKeyConstraint("key", name="pk_app_settings"),
    )

    # 20. SQLite FTS5 virtual table + sync triggers for fast local page text search
    if not is_pg:
        from app.core.database import sync_sqlite_pages_fts

        if op.get_context().as_sql:
            op.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts "
                "USING fts5(document_id UNINDEXED, page_number UNINDEXED, raw_text);"
            )
        else:
            sync_sqlite_pages_fts(op.get_bind())


def downgrade() -> None:
    is_pg = _is_postgresql()

    if not is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_pages_fts_insert;")
        op.execute("DROP TRIGGER IF EXISTS trg_pages_fts_update;")
        op.execute("DROP TRIGGER IF EXISTS trg_pages_fts_delete;")
        op.execute("DROP TABLE IF EXISTS pages_fts;")

    op.drop_table("app_settings")
    op.drop_table("conversation_messages")
    op.drop_table("conversations")
    op.drop_table("ai_usage_logs")
    op.drop_table("ai_remote_files")
