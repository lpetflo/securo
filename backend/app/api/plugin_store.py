"""A plugin's own records, reached by the plugin's tokens (ADR 0097).

Plugin code (a sync, a routine, an action) reads and writes its store here
with the token it was given. The token names the plugin (`AccessToken.plugin_id`)
and its workspace; a personal access token or a session is refused. Reads
need membership; writes go through the workspace write gate, so a viewer's
token can read the store but never change it. A plugin's page reaches the
same records through the session routes on `/api/plugins` instead.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_active_user
from app.core.database import get_async_session
from app.core.feature_flags import feature_flag
from app.core.workspace_context import WorkspaceContext, current_workspace, current_writable_workspace
from app.models.access_token import AccessToken
from app.models.user import User
from app.plugins import store as plugin_store
from app.schemas.plugin import PluginRecordRead, PluginRecordWrite


def _plugins_enabled() -> None:
    if not feature_flag("PLUGINS_ENABLED"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plugins are not enabled")


def require_plugin_token(
    request: Request, _: User = Depends(current_active_user)
) -> AccessToken:
    """The access token of this request, only when it belongs to a plugin."""
    token = getattr(request.state, "access_token", None)
    if token is None or not token.plugin_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only a plugin's own token can use a plugin store"
        )
    return token


router = APIRouter(
    prefix="/api/plugin-store", tags=["plugin-store"], dependencies=[Depends(_plugins_enabled)]
)


def _store_error(exc: plugin_store.StoreError) -> HTTPException:
    if isinstance(exc, (plugin_store.VersionConflict, plugin_store.RecordLimitReached)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


def _owned(token: AccessToken, ctx: WorkspaceContext) -> str:
    if token.workspace_id != ctx.workspace.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This access token belongs to another workspace")
    assert token.plugin_id is not None
    return token.plugin_id


@router.get("/{collection}", response_model=list[PluginRecordRead])
async def list_records(
    collection: str,
    prefix: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=plugin_store.DEFAULT_LIST_LIMIT, ge=1, le=plugin_store.MAX_LIST_LIMIT),
    ctx: WorkspaceContext = Depends(current_workspace),
    token: AccessToken = Depends(require_plugin_token),
    session: AsyncSession = Depends(get_async_session),
):
    plugin_id = _owned(token, ctx)
    try:
        rows = await plugin_store.list_records(
            session, ctx.workspace.id, plugin_id, collection, prefix=prefix, limit=limit
        )
    except plugin_store.StoreError as exc:
        raise _store_error(exc)
    return [PluginRecordRead.model_validate(row) for row in rows]


@router.get("/{collection}/{key}", response_model=PluginRecordRead)
async def get_record(
    collection: str,
    key: str,
    ctx: WorkspaceContext = Depends(current_workspace),
    token: AccessToken = Depends(require_plugin_token),
    session: AsyncSession = Depends(get_async_session),
):
    plugin_id = _owned(token, ctx)
    try:
        row = await plugin_store.get_record(session, ctx.workspace.id, plugin_id, collection, key)
    except plugin_store.StoreError as exc:
        raise _store_error(exc)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")
    return PluginRecordRead.model_validate(row)


@router.put("/{collection}/{key}", response_model=PluginRecordRead)
async def put_record(
    collection: str,
    key: str,
    body: PluginRecordWrite,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    token: AccessToken = Depends(require_plugin_token),
    session: AsyncSession = Depends(get_async_session),
):
    plugin_id = _owned(token, ctx)
    try:
        row = await plugin_store.put_record(
            session, ctx.workspace.id, plugin_id, collection, key, body.data,
            expected_version=body.expected_version,
        )
    except plugin_store.StoreError as exc:
        raise _store_error(exc)
    read = PluginRecordRead.model_validate(row)
    await session.commit()
    return read


@router.delete("/{collection}/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_record(
    collection: str,
    key: str,
    expected_version: int | None = Query(default=None, ge=0),
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    token: AccessToken = Depends(require_plugin_token),
    session: AsyncSession = Depends(get_async_session),
):
    plugin_id = _owned(token, ctx)
    try:
        deleted = await plugin_store.delete_record(
            session, ctx.workspace.id, plugin_id, collection, key, expected_version=expected_version
        )
    except plugin_store.StoreError as exc:
        raise _store_error(exc)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
