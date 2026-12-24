"""OpsMesh 2.0 — lead_sources table + leads.source_ref attribution column.

Adds:
  lead_sources  — user-created inbound lead sources (the "Lead sources"
                  integration in the Integrations portal). Each row carries
                  the public ingest token and per-source delivery stats.
  leads.source_ref — denormalized source NAME on the lead (kept after the
                  source is rotated/deleted) so the Leads page can show
                  "webhook · via Website contact form".

The runtime schema (adapters/db/schema.py) also creates these idempotently
at startup (including a guarded ALTER for existing `leads` tables), so this
migration is for Alembic-managed deployments and schema-integrity review.

Run: alembic upgrade head
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision = "003_lead_sources"
down_revision = "002_opsmesh2_memory_chat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lead_sources",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("workspace_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False, server_default="webhook"),
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("accepted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicate", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("suppressed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_event_at", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index(
        "uq_lead_sources_token", "lead_sources", ["token"], unique=True,
    )
    op.create_index(
        "idx_lead_sources_workspace", "lead_sources",
        ["workspace_id", "created_at"],
    )

    # Attribution column on existing leads tables. SQLite/Postgres both
    # support ADD COLUMN; the runtime init also guards this idempotently.
    with op.batch_alter_table("leads") as batch:
        batch.add_column(sa.Column("source_ref", sa.Text(), nullable=True))
    op.create_index(
        "idx_leads_source_ref", "leads", ["workspace_id", "source_ref"],
    )


def downgrade() -> None:
    op.drop_index("idx_leads_source_ref", table_name="leads")
    with op.batch_alter_table("leads") as batch:
        batch.drop_column("source_ref")
    op.drop_index("idx_lead_sources_workspace", table_name="lead_sources")
    op.drop_index("uq_lead_sources_token", table_name="lead_sources")
    op.drop_table("lead_sources")
