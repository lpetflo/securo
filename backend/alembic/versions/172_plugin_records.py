"""plugin pages, store and actions: records and plugin-bound tokens (ADR 0097)

Revision ID: 172
Revises: 171
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "172"
down_revision: Union[str, None] = "171"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "plugin_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plugin_id", sa.String(120), nullable=False),
        sa.Column("collection", sa.String(64), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "plugin_id", "collection", "key",
            name="uq_plugin_records_workspace_plugin_collection_key",
        ),
    )
    op.create_index("ix_plugin_records_workspace_id", "plugin_records", ["workspace_id"])

    op.add_column("access_tokens", sa.Column("plugin_id", sa.String(120), nullable=True))
    op.create_index("ix_access_tokens_plugin_id", "access_tokens", ["plugin_id"])
    # Tokens a plugin connection already had become plugin tokens: they reach
    # the plugin's own store and nothing else beyond their scopes.
    op.execute(
        "UPDATE access_tokens SET plugin_id = ("
        "SELECT plugin_connections.plugin_id FROM plugin_connections "
        "WHERE plugin_connections.access_token_id = access_tokens.id LIMIT 1"
        ") WHERE plugin_id IS NULL AND EXISTS ("
        "SELECT 1 FROM plugin_connections WHERE plugin_connections.access_token_id = access_tokens.id)"
    )


def downgrade() -> None:
    op.drop_index("ix_access_tokens_plugin_id", table_name="access_tokens")
    op.drop_column("access_tokens", "plugin_id")
    op.drop_index("ix_plugin_records_workspace_id", table_name="plugin_records")
    op.drop_table("plugin_records")
