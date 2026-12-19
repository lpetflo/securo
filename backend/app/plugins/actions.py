"""Calling a plugin's actions from its page (ADR 0097).

An action is one call of the plugin's `action(params, context)` method in the
runner. Securo mints a short-lived token for it, limited to the plugin's
declared scopes and to the caller's role (a viewer's call gets a read-only
token), hands it over as `context.securo["token"]`, and revokes it when the
call ends. Calling an action marked `writes` needs write access to the
workspace before the plugin runs; the route checks that.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import app_clock
from app.core.access_token_scopes import is_write_scope
from app.core.config import get_settings
from app.models.access_token import AccessToken
from app.models.workspace_plugin import WorkspacePlugin
from app.plugins import runner
from app.plugins.connections import mask
from app.plugins.manifest import PluginAction, localized, parse_manifest
from app.services import access_token_service

logger = logging.getLogger(__name__)

#: How long one action call may run. The operator sets it with
#: `PLUGIN_ACTION_TIMEOUT_SECONDS` (the runner's own call timeout still caps it).
def action_timeout_seconds() -> int:
    """The action call timeout, bounded so a stalled plugin can't pin a slot."""
    return get_settings().plugin_action_timeout_seconds


#: The largest arguments and result an action may carry.
MAX_ARGS_BYTES = 64 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024


class ActionNotFound(Exception):
    """The plugin isn't installed here, or has no such action."""


class ActionInvalid(ValueError):
    """The arguments break the action contract."""


class ActionUnavailable(Exception):
    """The plugin's action can't run now; the message says why."""


class ActionFailed(Exception):
    """The plugin's action ran and failed; `kind` says how."""

    def __init__(self, kind: str, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message


async def installed_action(
    session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, action_key: str
) -> tuple[WorkspacePlugin, Any, PluginAction]:
    record = await session.scalar(
        select(WorkspacePlugin).where(
            WorkspacePlugin.workspace_id == workspace_id, WorkspacePlugin.plugin_id == plugin_id
        )
    )
    if record is None or not record.manifest:
        raise ActionNotFound("Plugin not found")
    manifest = parse_manifest(record.manifest)
    action = next((a for a in manifest.contributes.actions if a.key == action_key), None)
    if action is None:
        raise ActionNotFound("Action not found")
    return record, manifest, action


async def run_action(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    plugin_id: str,
    action_key: str,
    args: dict[str, Any],
    role: str,
    can_write: bool,
    lang: str = "en",
) -> Any:
    """Run one action; raises ActionNotFound / ActionInvalid / ActionUnavailable / ActionFailed."""
    record, manifest, action = await installed_action(session, workspace_id, plugin_id, action_key)
    commit = record.commit
    try:
        payload = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ActionInvalid("The action arguments must be JSON") from exc
    if len(payload.encode("utf-8")) > MAX_ARGS_BYTES:
        raise ActionInvalid("The action arguments are too large")
    if not runner.configured():
        raise ActionUnavailable("plugins with code need the plugin runner (the `plugins` profile)")

    declared = [s.scope for s in manifest.api_scopes]
    scopes = [s for s in declared if can_write or not is_write_scope(s)]
    label = localized(action.name or manifest.name, lang)
    timeout = action_timeout_seconds()
    token, raw = await access_token_service.create_token(
        session,
        workspace_id=workspace_id,
        user_id=user_id,
        can_write=can_write,
        name=f"{localized(manifest.name, lang)}: {label}"[:100],
        scopes=scopes,
        expires_in_days=None,
        commit=True,
        plugin_id=plugin_id,
        # The token has to outlive its own call, whatever the configured timeout.
        expires_in_seconds=max(2 * timeout, 120),
        allow_empty_scopes=True,
    )
    token_id = token.id
    try:
        timezone = app_clock.app_timezone().key or "UTC"
    except Exception:  # noqa: BLE001 - outside a resolved calendar the workspace is UTC
        timezone = "UTC"
    securo = {
        "api_url": get_settings().plugins_api_url,
        "workspace_id": str(workspace_id),
        "plugin_id": plugin_id,
        "timezone": timezone,
        "token": raw,
    }
    params = {"name": action.key, "args": args, "role": role, "can_write": can_write}

    async def call_once() -> Any:
        async with runner.RunnerClient() as client:
            return await client.call(
                plugin_id, "action", params, securo=securo, commit=commit, timeout=timeout
            )

    try:
        try:
            result = await call_once()
        except runner.RunnerRefused as exc:
            if exc.status != 404:
                raise ActionUnavailable(f"the plugin runner refused the action: {exc}") from exc
            from app.plugins.connections import _reinstall

            if not await _reinstall(record):
                raise ActionUnavailable("the plugin's code is not on the plugin runner") from exc
            result = await call_once()
        except runner.PluginCallFailed as exc:
            raise ActionFailed(exc.kind, mask(exc.message, {"token": raw})) from exc
        except runner.RunnerUnavailable as exc:
            raise ActionUnavailable(str(exc)) from exc
        except runner.RunnerRefused as exc:
            raise ActionUnavailable(f"the plugin runner refused the action: {exc}") from exc
        try:
            size = len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
        except (TypeError, ValueError):
            size = 0
        if size > MAX_RESULT_BYTES:
            raise ActionInvalid("The action returned more data than a page can receive")
        return result
    finally:
        await _revoke(session, token_id)


async def _revoke(session: AsyncSession, token_id: uuid.UUID) -> None:
    """A token minted for one action is dead before the response leaves."""
    try:
        await session.execute(
            update(AccessToken).where(AccessToken.id == token_id).values(revoked_at=datetime.now(timezone.utc))
        )
        await session.commit()
    except Exception:  # noqa: BLE001 - it expires on its own shortly; never fail the action for this
        logger.exception("Could not revoke an action token; it expires on its own")
        await session.rollback()
