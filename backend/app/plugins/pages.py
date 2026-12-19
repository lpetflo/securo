"""Serving a plugin page's bundle from the commit the workspace installed (ADR 0097).

The bundle is part of the plugin's code archive: the catalog pins it to a
commit and sha256, the runner unpacked that copy read-only, and Securo reads
the entry (and optional stylesheet) out of it. The text is made safe to embed
inline in a sandboxed iframe, and the base64 SHA-256 of the exact embedded
text is returned as the hash the frame's CSP allows.
"""
from __future__ import annotations

import base64
import hashlib
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.workspace_plugin import WorkspacePlugin
from app.plugins import runner
from app.plugins.manifest import Manifest, Page, parse_manifest

#: The largest single bundle file Securo serves.
MAX_BUNDLE_BYTES = 4 * 1024 * 1024
#: The bridge protocol major the host speaks (issue #2113).
SDK_MAJOR = 1

_CLOSE_SCRIPT = re.compile(r"</(script)", re.IGNORECASE)
_CLOSE_STYLE = re.compile(r"</(style)", re.IGNORECASE)


class PageNotFound(Exception):
    """The plugin isn't installed here, or has no such page."""


class PageUnavailable(Exception):
    """The page can't be served right now; the message says why."""


@dataclass(frozen=True)
class _Target:
    plugin_id: str
    commit: str
    manifest: Manifest
    page: Page


def inline_js(text: str) -> str:
    """JS that can sit inside a `<script>` element: `</script` can't close it."""
    return _CLOSE_SCRIPT.sub(lambda m: f"<\\/{m.group(1)}", text)


def inline_css(text: str) -> str:
    """CSS that can sit inside a `<style>` element: `</style` can't close it."""
    return _CLOSE_STYLE.sub(lambda m: f"<\\/{m.group(1)}", text)


def csp_hash(text: str) -> str:
    """The base64 SHA-256 a Content-Security-Policy hash source expects."""
    return base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


async def _target(session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, page_key: str) -> _Target:
    record = await session.scalar(
        select(WorkspacePlugin).where(
            WorkspacePlugin.workspace_id == workspace_id, WorkspacePlugin.plugin_id == plugin_id
        )
    )
    if record is None or not record.manifest:
        raise PageNotFound("Plugin not found")
    manifest = parse_manifest(record.manifest)
    page = next((p for p in manifest.contributes.pages if p.key == page_key), None)
    if page is None:
        raise PageNotFound("Page not found")
    return _Target(record.plugin_id, record.commit, manifest, page)


async def _fetch(target: _Target) -> tuple[bytes, bytes | None]:
    async with runner.RunnerClient() as client:
        js = await client.read_file(target.plugin_id, commit=target.commit, path=target.page.entry)
        css = (
            await client.read_file(target.plugin_id, commit=target.commit, path=target.page.style)
            if target.page.style
            else None
        )
    return js, css


async def page_bundle(
    session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, page_key: str
) -> dict[str, Any]:
    """The page's bundle as the bridge needs it; raises PageNotFound / PageUnavailable."""
    target = await _target(session, workspace_id, plugin_id, page_key)
    if not runner.configured():
        raise PageUnavailable("plugins with code need the plugin runner (the `plugins` profile)")
    try:
        js_bytes, css_bytes = await _fetch(target)
    except runner.RunnerRefused as exc:
        if exc.status != 404:
            raise PageUnavailable(f"the plugin runner refused the page ({exc.status})") from exc
        # The runner lost this commit (a new volume, say): put it back once from
        # the catalog, as a sync does, then try again.
        try:
            restored = await _reinstall_from_record(session, workspace_id, plugin_id, target.commit)
        except Exception:
            restored = False
        if not restored:
            raise PageNotFound("Page bundle is not on the plugin runner") from exc
        try:
            js_bytes, css_bytes = await _fetch(target)
        except runner.RunnerRefused as again:
            raise PageNotFound("Page bundle is not on the plugin runner") from again
        except runner.RunnerUnavailable as exc:
            raise PageUnavailable(str(exc)) from exc
    except runner.RunnerUnavailable as exc:
        raise PageUnavailable(str(exc)) from exc

    for name, data in (("entry", js_bytes), ("style", css_bytes)):
        if data is not None and len(data) > MAX_BUNDLE_BYTES:
            raise PageUnavailable(f"the page {name} is larger than {MAX_BUNDLE_BYTES // (1024 * 1024)} MB")
    try:
        js = inline_js(js_bytes.decode("utf-8"))
        css_text = css_bytes.decode("utf-8") if css_bytes is not None else None
    except UnicodeDecodeError as exc:
        raise PageUnavailable("the page bundle must be UTF-8 text") from exc
    css = inline_css(css_text) if css_text is not None else None
    page, manifest = target.page, target.manifest
    return {
        "key": page.key,
        "title": page.title,
        "description": page.description,
        "js": js,
        "css": css,
        "script_sha256": csp_hash(js),
        "style_sha256": csp_hash(css) if css is not None else None,
        "sdk_major": SDK_MAJOR,
        "scopes": [s.scope for s in manifest.api_scopes],
        "actions": [
            {"key": a.key, "name": a.name, "description": a.description, "writes": a.writes}
            for a in manifest.contributes.actions
        ],
    }


async def _reinstall_from_record(
    session: AsyncSession, workspace_id: uuid.UUID, plugin_id: str, commit: str
) -> bool:
    record = await session.scalar(
        select(WorkspacePlugin).where(
            WorkspacePlugin.workspace_id == workspace_id,
            WorkspacePlugin.plugin_id == plugin_id,
            WorkspacePlugin.commit == commit,
        )
    )
    if record is None or not record.manifest:
        return False
    from app.plugins.connections import _reinstall

    return await _reinstall(record)
