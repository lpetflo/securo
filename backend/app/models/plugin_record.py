"""Records a plugin keeps for a workspace: its own JSON document store (ADR 0097).

One row per (workspace, plugin, collection, key). The store belongs to one
plugin in one workspace: another plugin, or the same plugin in another
workspace, can't read or write it. Removing the plugin from a workspace
deletes its rows unless the person asked to keep them.
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PluginRecord(Base):
    __tablename__ = "plugin_records"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "plugin_id", "collection", "key",
            name="uq_plugin_records_workspace_plugin_collection_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), index=True, nullable=False
    )
    plugin_id: Mapped[str] = mapped_column(String(120), nullable=False)
    collection: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    # Any JSON value; `null` is stored as JSON null, never SQL NULL.
    data: Mapped[Any] = mapped_column(JSON, nullable=False, default=None)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
