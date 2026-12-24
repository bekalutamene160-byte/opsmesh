"""OpsMesh 2.0 — lead_memory + chat_messages tables.

Adds the two new tables introduced by the OpsMesh 2.0 upgrade:
  lead_memory    — durable relationship memory (deduped by content hash)
  chat_messages  — website chatbot conversation history

The runtime schema (adapters/db/schema.py) also creates these tables
idempotently at startup; this migration exists for Alembic-managed
deployments and schema-integrity review.

Run: alembic upgrade head
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision = "002_opsmesh2_memory_chat"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lead_memory",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("workspace_id", sa.Text(), nullable=False),
        sa.Column("lead_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False, server_default="observation"),
        sa.Column("source", sa.Text(), nullable=False, server_default="agent"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index(
        "idx_memory_workspace_lead", "lead_memory",
        ["workspace_id", "lead_id", "created_at"],
    )
    op.create_index(
        "uq_memory_content", "lead_memory",
        ["workspace_id", "lead_id", "content_hash"], unique=True,
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("workspace_id", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("lead_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index(
        "idx_chat_workspace_session", "chat_messages",
        ["workspace_id", "session_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_chat_workspace_session", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("uq_memory_content", table_name="lead_memory")
    op.drop_index("idx_memory_workspace_lead", table_name="lead_memory")
    op.drop_table("lead_memory")
