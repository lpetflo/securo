"""plugin routines can ask for an earlier next run (ADR 0098)

Revision ID: 173
Revises: 172
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "173"
down_revision: Union[str, None] = "172"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "plugin_connection_routines",
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("plugin_connection_routines", "next_run_at")
