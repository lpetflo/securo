"""Per-workspace, per-plugin JSON document store (ADR 0097).

Every plugin installed in a workspace keeps its own records here: a
schemaless collection of JSON documents, addressed by `(collection, key)`.
The plugin reads and writes them with its own token (and its pages through
the host bridge); nothing else can see them. Documents are capped in size
and count so a plugin can't fill the database, and `version` lets a writer
refuse to overwrite a record that changed since it read it.

The store is not interpreted: money inside a record stays a string, and a
reference to a core row is a plain value.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plugin_record import PluginRecord

COLLECTION_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")
#: The largest one document's JSON may be, in UTF-8 bytes.
MAX_DATA_BYTES = 64 * 1024
#: Caps per plugin in one workspace.
MAX_RECORDS = 5000
MAX_COLLECTIONS = 50
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500


class StoreError(ValueError):
    """The request breaks the store's contract; the message is safe to show."""


class VersionConflict(StoreError):
    """The record changed since the version the caller read."""


class RecordLimitReached(StoreError):
    """The plugin's store in this workspace is full."""


def check_collection(collection: str) -> str:
    if not isinstance(collection, str) or not COLLECTION_PATTERN.fullmatch(collection):
        raise StoreError("a collection is lowercase letters, digits, - and _, up to 64 characters")
    return collection


def check_key(key: str) -> str:
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key):
        raise StoreError("a key is letters, digits, . _ : - up to 200 characters, starting with a letter or digit")
    return key


def _encoded(data: Any) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StoreError("a record holds JSON only") from exc
    if len(text.encode("utf-8")) > MAX_DATA_BYTES:
        raise StoreError(f"a record holds at most {MAX_DATA_BYTES // 1024} KB")
    return text


def _scope(workspace_id: uuid.UUID, plugin_id: str, collection: str | None = None):
    clauses = [PluginRecord.workspace_id == workspace_id, PluginRecord.plugin_id == plugin_id]
    if collection is not None:
        clauses.append(PluginRecord.collection == collection)
    return clauses


async def get_record(
    session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, collection: str, key: str
) -> PluginRecord | None:
    check_collection(collection)
    check_key(key)
    return await session.scalar(select(PluginRecord).where(*_scope(workspace_id, plugin_id, collection), PluginRecord.key == key))


async def list_records(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    plugin_id: str,
    collection: str,
    *,
    prefix: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
) -> list[PluginRecord]:
    check_collection(collection)
    if not isinstance(limit, int) or limit < 1:
        raise StoreError("limit must be at least 1")
    limit = min(limit, MAX_LIST_LIMIT)
    query = select(PluginRecord).where(*_scope(workspace_id, plugin_id, collection))
    if prefix:
        if len(prefix) > 200:
            raise StoreError("a prefix holds at most 200 characters")
        query = query.where(PluginRecord.key.startswith(prefix, autoescape=True))
    rows = await session.scalars(query.order_by(PluginRecord.key).limit(limit))
    return list(rows.all())


async def _check_room(session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, collection: str) -> None:
    total = await session.scalar(select(func.count()).select_from(PluginRecord).where(*_scope(workspace_id, plugin_id)))
    if int(total or 0) >= MAX_RECORDS:
        raise RecordLimitReached(f"a plugin keeps at most {MAX_RECORDS} records in a workspace")
    exists = await session.scalar(
        select(PluginRecord.id).where(*_scope(workspace_id, plugin_id, collection)).limit(1)
    )
    if exists is not None:
        return
    collections = await session.scalar(
        select(func.count(func.distinct(PluginRecord.collection))).where(*_scope(workspace_id, plugin_id))
    )
    if int(collections or 0) >= MAX_COLLECTIONS:
        raise RecordLimitReached(f"a plugin keeps at most {MAX_COLLECTIONS} collections in a workspace")


async def put_record(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    plugin_id: str,
    collection: str,
    key: str,
    data: Any,
    *,
    expected_version: int | None = None,
) -> PluginRecord:
    """Create or replace a record; bumps `version`.

    With `expected_version`, refuses if the stored record isn't at that
    version (0 means "only if absent"). Flushes without committing.
    """
    check_collection(collection)
    check_key(key)
    _encoded(data)
    if expected_version is not None and expected_version < 0:
        raise StoreError("expected_version can't be negative")
    row = await session.scalar(
        select(PluginRecord).where(*_scope(workspace_id, plugin_id, collection), PluginRecord.key == key)
    )
    if row is not None:
        if expected_version is not None and row.version != expected_version:
            raise VersionConflict(f"record {collection}/{key} is at version {row.version}, not {expected_version}")
        row.data = data
        row.version = row.version + 1
    else:
        if expected_version not in (None, 0):
            raise VersionConflict(f"record {collection}/{key} does not exist")
        await _check_room(session, workspace_id, plugin_id, collection)
        row = PluginRecord(
            id=uuid.uuid4(), workspace_id=workspace_id, plugin_id=plugin_id,
            collection=collection, key=key, data=data, version=1,
        )
        session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def delete_record(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    plugin_id: str,
    collection: str,
    key: str,
    *,
    expected_version: int | None = None,
) -> bool:
    check_collection(collection)
    check_key(key)
    row = await session.scalar(
        select(PluginRecord).where(*_scope(workspace_id, plugin_id, collection), PluginRecord.key == key)
    )
    if row is None:
        return False
    if expected_version is not None and row.version != expected_version:
        raise VersionConflict(f"record {collection}/{key} is at version {row.version}, not {expected_version}")
    await session.delete(row)
    await session.flush()
    return True


async def count_records(session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str) -> int:
    total = await session.scalar(select(func.count()).select_from(PluginRecord).where(*_scope(workspace_id, plugin_id)))
    return int(total or 0)


async def delete_plugin(session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str) -> int:
    """Drop every record a plugin keeps in a workspace; returns how many."""
    total = await count_records(session, workspace_id, plugin_id)
    if total:
        await session.execute(sa_delete(PluginRecord).where(*_scope(workspace_id, plugin_id)))
        await session.flush()
    return total
