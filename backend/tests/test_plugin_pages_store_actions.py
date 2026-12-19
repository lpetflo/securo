"""Plugin pages, actions and the per-workspace store (ADR 0097).

The runner is the real one, in process with a temporary data folder (as in
`test_code_plugins`), so an action's code really runs in a subprocess.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import tarfile
import uuid

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access_token_scopes import ALL_SCOPES, grants, required_scope
from app.models.access_token import AccessToken
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.models.workspace_plugin import WorkspacePlugin
from app.plugins import pages, runner, service, store as plugin_store
from app.plugins.manifest import parse_manifest
from app.services import access_token_service
from tests import test_code_plugins as code_plugins
from tests.test_code_plugins import PLUGIN, V1

catalog = code_plugins.catalog
plugin_runner = code_plugins.plugin_runner
sync_locks = code_plugins.sync_locks
ids = code_plugins.ids

SOURCE = '''
class Plugin:
    def action(self, params, context):
        name = params["name"]
        args = params.get("args") or {}
        securo = context.securo
        if name == "ping":
            return {
                "pong": args.get("value"),
                "role": params.get("role"),
                "can_write": params.get("can_write"),
                "plugin_id": securo.get("plugin_id"),
                "workspace_id": securo.get("workspace_id"),
                "timezone": securo.get("timezone"),
            }
        if name == "token_info":
            return {"token": securo.get("token"), "role": params.get("role"), "can_write": params.get("can_write")}
        if name == "fail":
            raise RuntimeError("boom " + str(securo.get("token")))
        return {"ok": True}

plugin = Plugin()
'''
JS_BUNDLE = 'window.__x = "</script><script>alert(1)</script>";\nconsole.log("hi");\n'
CSS_BUNDLE = 'body { color: red; }\n/* </style><script>bad()</script> */\n'


def _package(files: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            payload = data.encode() if isinstance(data, str) else data
            info = tarfile.TarInfo(f"acme-securo-ledger-abc/{name}")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _manifest() -> dict:
    return {
        "id": PLUGIN,
        "name": "Ledger pages",
        "description": "A plugin with a page, actions and its own store.",
        "version": "1.0.0",
        "repository": "https://github.com/acme/securo-ledger",
        "license": "MIT",
        "min_securo_version": "0.1.0",
        "runtime": {"entrypoint": "ledger:plugin"},
        "api_scopes": [
            {"scope": "transactions:read", "purpose": "Reads transactions for the page"},
            {"scope": "ai:write", "purpose": "Analyzes transactions with an agent"},
        ],
        "contributes": {
            "pages": [
                {
                    "key": "home",
                    "title": "Ledger home",
                    "description": "Everything in one place",
                    "entry": "ui/dist/index.js",
                    "style": "ui/dist/index.css",
                    "nav": {"section": "plugins", "icon": "sparkles"},
                }
            ],
            "actions": [
                {"key": "ping", "name": "Ping", "description": "Answers pong"},
                {"key": "token_info", "name": "Token info"},
                {"key": "save", "name": "Save", "writes": True},
                {"key": "fail", "name": "Fail"},
            ],
        },
    }


@pytest.fixture
def page_catalog(catalog):
    catalog.manifests[V1] = _manifest()
    catalog.archives[V1] = _package(
        {"ledger.py": SOURCE, "ui/dist/index.js": JS_BUNDLE, "ui/dist/index.css": CSS_BUNDLE}
    )
    return catalog


async def _token(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    plugin_id: str | None = PLUGIN,
    scopes: list[str] | None = None,
    can_write: bool = True,
    allow_empty: bool = False,
) -> tuple[AccessToken, str]:
    token, raw = await access_token_service.create_token(
        session,
        workspace_id=workspace_id,
        user_id=user_id,
        can_write=can_write,
        name="plugin test",
        scopes=scopes if scopes is not None else ["transactions:read"],
        expires_in_days=None,
        plugin_id=plugin_id,
        allow_empty_scopes=allow_empty,
    )
    return token, raw


# --- The manifest ------------------------------------------------------------------


def test_the_manifest_accepts_pages_and_actions():
    manifest = parse_manifest(_manifest())
    assert [p.key for p in manifest.contributes.pages] == ["home"]
    page = manifest.contributes.pages[0]
    assert page.entry == "ui/dist/index.js" and page.style == "ui/dist/index.css"
    assert page.nav is not None and page.nav.section == "plugins" and page.nav.icon == "sparkles"
    assert [(a.key, a.writes) for a in manifest.contributes.actions] == [
        ("ping", False), ("token_info", False), ("save", True), ("fail", False),
    ]


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.pop("runtime"),
        lambda m: m["contributes"]["pages"][0].update(entry="ui/dist/index.txt"),
        lambda m: m["contributes"]["pages"][0].update(entry="../outside.js"),
        lambda m: m["contributes"]["pages"][0].update(entry="ui/../../outside.js"),
        lambda m: m["contributes"]["pages"][0].update(style="ui/dist/index.js"),
        lambda m: m["contributes"]["pages"][0].update(nav={"section": "elsewhere"}),
        lambda m: m["contributes"]["pages"].append(copy.deepcopy(m["contributes"]["pages"][0])),
        lambda m: m["contributes"]["actions"].append({"key": "ping", "name": "Again"}),
        lambda m: m["contributes"]["actions"].extend(
            [{"key": f"a{n}"} for n in range(21)]
        ),
        lambda m: m["contributes"].update(pages=[], actions=[]),
    ],
    ids=[
        "no-runtime", "entry-not-js", "entry-parent", "entry-escape", "style-not-css",
        "bad-section", "duplicate-page", "duplicate-action", "too-many-actions", "nothing-left",
    ],
)
def test_bad_pages_and_actions_are_rejected(change):
    manifest = _manifest()
    change(manifest)
    with pytest.raises(ValidationError):
        parse_manifest(manifest)


def test_pages_and_actions_alone_justify_a_runtime():
    manifest = _manifest()
    pages_only = copy.deepcopy(manifest)
    pages_only["contributes"] = {"pages": manifest["contributes"]["pages"]}
    assert parse_manifest(pages_only).has_code
    actions_only = copy.deepcopy(manifest)
    actions_only["contributes"] = {"actions": manifest["contributes"]["actions"]}
    assert parse_manifest(actions_only).has_code


# --- Scopes and tokens -------------------------------------------------------------


def test_ai_scope_is_catalogued_and_plugin_store_stays_session_or_plugin_only():
    assert "ai:read" in ALL_SCOPES and "ai:write" in ALL_SCOPES
    assert required_scope("POST", "/api/plugin-ai/complete") == "ai:write"
    assert required_scope("GET", "/api/plugin-ai/agents") == "ai:read"
    assert grants(["ai:write"], "ai:read")
    assert not grants(["ai:read"], "ai:write")
    # The plugin's own store is open to plugin tokens only; the routes themselves
    # refuse every other token and gate writes on the member's role.
    assert required_scope("PUT", "/api/plugin-store/notes/a") == ""
    assert required_scope("GET", "/api/plugin-store/notes") == ""
    # Plugin management and page records stay closed to every token.
    assert required_scope("GET", "/api/plugins/acme/ledger/records/notes") is None
    assert required_scope("POST", "/api/plugins/acme/ledger/actions/ping") is None


# --- The store -----------------------------------------------------------------------


async def test_plugin_store_roundtrip_versions_and_limits(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws = test_workspace.id
    _, raw = await _token(session, ws, test_user.id)
    headers = {"Authorization": f"Bearer {raw}"}

    created = await client.put(
        "/api/plugin-store/notes/a", headers=headers, json={"data": {"text": "hello", "n": 1}}
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["version"] == 1 and body["data"] == {"text": "hello", "n": 1}
    assert body["collection"] == "notes" and body["key"] == "a"

    fetched = await client.get("/api/plugin-store/notes/a", headers=headers)
    assert fetched.status_code == 200 and fetched.json()["data"]["text"] == "hello"

    # JSON scalars are documents too; null round-trips.
    null_doc = await client.put("/api/plugin-store/notes/nothing", headers=headers, json={"data": None})
    assert null_doc.status_code == 200 and null_doc.json()["data"] is None

    await client.put("/api/plugin-store/notes/ab", headers=headers, json={"data": [1, 2]})
    await client.put("/api/plugin-store/other/z", headers=headers, json={"data": "z"})
    listed = await client.get("/api/plugin-store/notes", headers=headers, params={"prefix": "a"})
    assert listed.status_code == 200
    assert [r["key"] for r in listed.json()] == ["a", "ab"]
    all_notes = await client.get("/api/plugin-store/notes", headers=headers)
    assert [r["key"] for r in all_notes.json()] == ["a", "ab", "nothing"]

    # Optimistic concurrency: the wrong version is refused, the right one wins.
    stale = await client.put(
        "/api/plugin-store/notes/a", headers=headers, json={"data": {"text": "x"}, "expected_version": 7}
    )
    assert stale.status_code == 409
    updated = await client.put(
        "/api/plugin-store/notes/a", headers=headers, json={"data": {"text": "new"}, "expected_version": 1}
    )
    assert updated.status_code == 200 and updated.json()["version"] == 2
    created_only = await client.put(
        "/api/plugin-store/notes/a", headers=headers, json={"data": {"text": "x"}, "expected_version": 0}
    )
    assert created_only.status_code == 409

    # Contract checks: names, size, JSON.
    assert (await client.put("/api/plugin-store/Bad/notes", headers=headers, json={"data": 1})).status_code == 422
    assert (await client.put("/api/plugin-store/notes/-bad", headers=headers, json={"data": 1})).status_code == 422
    too_big = await client.put(
        "/api/plugin-store/notes/big", headers=headers, json={"data": "x" * (plugin_store.MAX_DATA_BYTES + 1)}
    )
    assert too_big.status_code == 422
    assert (
        await client.put("/api/plugin-store/notes/a", headers=headers, json={"data": {"x": 1}, "extra": True})
    ).status_code == 422

    deleted = await client.delete("/api/plugin-store/notes/a", headers=headers, params={"expected_version": 2})
    assert deleted.status_code == 204
    assert (await client.get("/api/plugin-store/notes/a", headers=headers)).status_code == 404
    assert (await client.delete("/api/plugin-store/notes/a", headers=headers)).status_code == 404


async def test_plugin_store_is_per_plugin_and_refuses_other_tokens(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws = test_workspace.id
    _, raw = await _token(session, ws, test_user.id)
    headers = {"Authorization": f"Bearer {raw}"}
    await client.put("/api/plugin-store/notes/a", headers=headers, json={"data": {"secret": "mine"}})

    # Another plugin's token sees nothing of it and shares no namespace.
    _, other_raw = await _token(session, ws, test_user.id, plugin_id="acme/other")
    other = {"Authorization": f"Bearer {other_raw}"}
    assert (await client.get("/api/plugin-store/notes", headers=other)).json() == []
    assert (await client.get("/api/plugin-store/notes/a", headers=other)).status_code == 404
    await client.put("/api/plugin-store/notes/a", headers=other, json={"data": {"secret": "theirs"}})
    assert (await client.get("/api/plugin-store/notes/a", headers=headers)).json()["data"] == {"secret": "mine"}

    # A personal access token has no plugin and can't touch any store.
    _, personal_raw = await _token(session, ws, test_user.id, plugin_id=None)
    personal = {"Authorization": f"Bearer {personal_raw}"}
    assert (await client.get("/api/plugin-store/notes", headers=personal)).status_code == 403
    assert (await client.put("/api/plugin-store/notes/x", headers=personal, json={"data": 1})).status_code == 403

    # An anonymous request is refused as usual; a session can't use this prefix either.
    assert (await client.get("/api/plugin-store/notes")).status_code == 401


async def test_plugin_store_workspace_and_role_gates(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, auth_headers, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws = test_workspace.id
    # A viewer member, with a viewer's plugin token (no write scopes).
    viewer = User(id=uuid.uuid4(), email="store-viewer@example.com", hashed_password="x", is_active=True, is_verified=True)
    session.add(viewer)
    await session.flush()
    session.add(WorkspaceMember(id=uuid.uuid4(), workspace_id=ws, user_id=viewer.id, role="viewer"))
    await session.commit()
    _, viewer_raw = await _token(session, ws, viewer.id, can_write=False, scopes=["transactions:read"])
    owner_token, owner_raw = await _token(session, ws, test_user.id)
    vheaders = {"Authorization": f"Bearer {viewer_raw}"}
    oheaders = {"Authorization": f"Bearer {owner_raw}"}

    await client.put("/api/plugin-store/notes/a", headers=oheaders, json={"data": "owner"})
    assert (await client.get("/api/plugin-store/notes/a", headers=vheaders)).status_code == 200
    assert (await client.put("/api/plugin-store/notes/a", headers=vheaders, json={"data": "viewer"})).status_code == 403
    assert (await client.delete("/api/plugin-store/notes/a", headers=vheaders)).status_code == 403
    assert (await client.get("/api/plugin-store/notes/a", headers=oheaders)).json()["data"] == "owner"

    # A token pinned to another workspace can't reach this one's records.
    owner_token.workspace_id = uuid.uuid4()
    await session.commit()
    assert (await client.get("/api/plugin-store/notes/a", headers=oheaders)).status_code in (403, 404)

    # Session routes under /api/plugins need the plugin installed here; sessions
    # never use the token-facing /api/plugin-store prefix.
    assert (await client.get(f"/api/plugins/{PLUGIN}/records/notes", headers=auth_headers)).status_code == 404
    assert (await client.get("/api/plugin-store/notes", headers=auth_headers)).status_code == 403


async def test_store_limits_collections_and_records(session: AsyncSession, test_user, test_workspace, monkeypatch):
    ws = test_workspace.id
    for index in range(plugin_store.MAX_COLLECTIONS):
        await plugin_store.put_record(session, ws, PLUGIN, f"c{index}", "k", 1)
    await session.commit()
    with pytest.raises(plugin_store.RecordLimitReached):
        await plugin_store.put_record(session, ws, PLUGIN, "one-too-many", "k", 1)
    # An existing collection still takes new keys.
    await plugin_store.put_record(session, ws, PLUGIN, "c0", "another", 2)
    await session.commit()
    monkeypatch.setattr(plugin_store, "MAX_RECORDS", 3)
    with pytest.raises(plugin_store.RecordLimitReached):
        await plugin_store.put_record(session, ws, PLUGIN, "c0", "one-more", 3)


# --- Pages, actions, installation and removal across the API ------------------------------


async def _install(session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID):
    plan = await service.plan(session, workspace_id, PLUGIN, "install", lang="en")
    return plan, await service.apply(
        session, workspace_id, user_id, PLUGIN, "install",
        commit=plan.commit, token=plan.sync.token, lang="en", is_owner=True,
    )


async def test_the_plan_lists_pages_actions_and_records(
    session: AsyncSession, client: AsyncClient, auth_headers, page_catalog, plugin_runner, ids, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws, user = ids
    plan, _ = await _install(session, ws, user)
    assert plan.code is not None
    assert [p["key"] for p in plan.code.pages] == ["home"]
    assert [a["key"] for a in plan.code.actions] == ["ping", "token_info", "save", "fail"]
    assert plan.code.actions[2]["writes"] is True

    installed = await client.get("/api/plugins", headers=auth_headers)
    assert installed.status_code == 200
    row = next(p for p in installed.json() if p["plugin_id"] == PLUGIN)
    assert [p["key"] for p in row["pages"]] == ["home"]
    assert [a["key"] for a in row["actions"]] == ["ping", "token_info", "save", "fail"]

    details = await client.get(f"/api/plugins/{PLUGIN}/plan", headers=auth_headers, params={"action": "remove"})
    assert details.status_code == 200
    assert details.json()["code"]["pages"][0]["key"] == "home"
    assert details.json()["code"]["records"] == 0


async def test_page_bundle_is_served_escaped_with_csp_hashes(
    session: AsyncSession, client: AsyncClient, auth_headers, viewer_auth_headers, page_catalog, plugin_runner, ids, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws, user = ids
    await _install(session, ws, user)
    url = f"/api/plugins/{PLUGIN}/pages/home/bundle"
    response = await client.get(url, headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["key"] == "home" and body["title"] == {"en": "Ledger home"}
    assert body["sdk_major"] == 1
    assert "</script" not in body["js"].lower() and "<\\/script" in body["js"]
    assert "</style" not in body["css"].lower() and "<\\/style" in body["css"]
    assert body["js"] == pages.inline_js(JS_BUNDLE)
    assert body["css"] == pages.inline_css(CSS_BUNDLE)
    assert body["script_sha256"] == base64.b64encode(hashlib.sha256(body["js"].encode()).digest()).decode()
    assert body["style_sha256"] == base64.b64encode(hashlib.sha256(body["css"].encode()).digest()).decode()
    assert body["scopes"] == ["transactions:read", "ai:write"]
    assert [a["key"] for a in body["actions"]] == ["ping", "token_info", "save", "fail"]

    # Viewers may open the page (they only get read-only actions later).
    assert (await client.get(url, headers=viewer_auth_headers)).status_code == 200
    # No such page; not installed in another workspace.
    assert (await client.get(f"/api/plugins/{PLUGIN}/pages/missing/bundle", headers=auth_headers)).status_code == 404
    other_ws = uuid.uuid4()
    assert (await client.get(url, headers={**auth_headers, "X-Workspace-Id": str(other_ws)})).status_code == 404


async def test_page_bundle_reports_runner_unavailable(
    session: AsyncSession, client: AsyncClient, auth_headers, page_catalog, plugin_runner, ids, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws, user = ids
    await _install(session, ws, user)
    monkeypatch.setattr(runner, "configured", lambda: False)
    response = await client.get(f"/api/plugins/{PLUGIN}/pages/home/bundle", headers=auth_headers)
    assert response.status_code == 503


async def test_actions_run_with_short_lived_scoped_tokens(
    session: AsyncSession, client: AsyncClient, auth_headers, viewer_auth_headers, page_catalog, plugin_runner, ids, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws, user = ids
    await _install(session, ws, user)

    ping = await client.post(f"/api/plugins/{PLUGIN}/actions/ping", headers=auth_headers, json={"args": {"value": "hi"}})
    assert ping.status_code == 200, ping.text
    result = ping.json()["result"]
    assert result["pong"] == "hi" and result["role"] == "owner" and result["can_write"] is True
    assert result["plugin_id"] == PLUGIN and result["workspace_id"] == str(ws) and result["timezone"]

    # The owner's action token carries every declared scope, belongs to the
    # plugin, is short-lived and is revoked before the response returns.
    info = (await client.post(f"/api/plugins/{PLUGIN}/actions/token_info", headers=auth_headers, json={})).json()["result"]
    raw = info["token"]
    assert raw.startswith("sct_")
    row = await session.scalar(
        select(AccessToken).where(AccessToken.token_hash == access_token_service.hash_token(raw))
    )
    assert row is not None and row.plugin_id == PLUGIN
    assert sorted(row.scopes) == ["ai:write", "transactions:read"]
    assert row.expires_at is not None and row.revoked_at is not None
    assert (await client.get("/api/plugin-store/notes", headers={"Authorization": f"Bearer {raw}"})).status_code == 401

    # A viewer gets a read-only token: write scopes are dropped, not widened.
    vinfo = (
        await client.post(f"/api/plugins/{PLUGIN}/actions/token_info", headers=viewer_auth_headers, json={})
    ).json()["result"]
    assert vinfo["role"] == "viewer" and vinfo["can_write"] is False
    vrow = await session.scalar(
        select(AccessToken).where(AccessToken.token_hash == access_token_service.hash_token(vinfo["token"]))
    )
    assert vrow is not None and vrow.scopes == ["transactions:read"]
    assert vrow.plugin_id == PLUGIN and vrow.revoked_at is not None

    # An action marked `writes` needs write access before the plugin runs.
    before = len((await session.scalars(select(AccessToken))).all())
    refused = await client.post(f"/api/plugins/{PLUGIN}/actions/save", headers=viewer_auth_headers, json={})
    assert refused.status_code == 403
    session.expire_all()
    after = len((await session.scalars(select(AccessToken))).all())
    assert after == before
    saved = await client.post(f"/api/plugins/{PLUGIN}/actions/save", headers=auth_headers, json={})
    assert saved.status_code == 200 and saved.json()["result"] == {"ok": True}

    # A plugin exception is a 502 and never echoes the token.
    failed = await client.post(f"/api/plugins/{PLUGIN}/actions/fail", headers=auth_headers, json={})
    assert failed.status_code == 502
    detail = failed.json()["detail"]
    assert "boom" in detail and "sct_" not in detail and "***" in detail

    # Unknown action; args must be an object; too large args refused.
    assert (await client.post(f"/api/plugins/{PLUGIN}/actions/nope", headers=auth_headers, json={})).status_code == 404
    assert (
        await client.post(f"/api/plugins/{PLUGIN}/actions/ping", headers=auth_headers, json={"args": []})
    ).status_code == 422
    too_big = await client.post(
        f"/api/plugins/{PLUGIN}/actions/ping", headers=auth_headers, json={"args": {"v": "x" * (70 * 1024)}}
    )
    assert too_big.status_code == 422


async def test_session_store_routes_and_removal_keeps_or_deletes_records(
    session: AsyncSession, client: AsyncClient, auth_headers, viewer_auth_headers, page_catalog, plugin_runner, ids, monkeypatch
):
    monkeypatch.setenv("PLUGINS_ENABLED", "true")
    ws, user = ids
    await _install(session, ws, user)
    base = f"/api/plugins/{PLUGIN}/records/notes"

    put = await client.put(f"{base}/a", headers=auth_headers, json={"data": {"text": "from the page"}})
    assert put.status_code == 200 and put.json()["version"] == 1
    listed = await client.get(base, headers=viewer_auth_headers)
    assert listed.status_code == 200 and [r["key"] for r in listed.json()] == ["a"]
    assert (
        await client.put(f"{base}/a", headers=viewer_auth_headers, json={"data": 1})
    ).status_code == 403
    stale = await client.put(f"{base}/a", headers=auth_headers, json={"data": 1, "expected_version": 5})
    assert stale.status_code == 409

    # Removal plan names the records; keeping them leaves them for a reinstall.
    plan = await service.plan(session, ws, PLUGIN, "remove", lang="en")
    assert plan.code is not None and plan.code.records == 1
    await service.apply(
        session, ws, user, PLUGIN, "remove", commit=plan.commit, token=plan.sync.token, lang="en",
        is_owner=True, keep_records=True,
    )
    assert await session.scalar(select(WorkspacePlugin).where(WorkspacePlugin.plugin_id == PLUGIN)) is None
    record = await plugin_store.get_record(session, ws, PLUGIN, "notes", "a")
    assert record is not None and record.data == {"text": "from the page"}

    # Reinstall, then remove for good: records go too.
    await _install(session, ws, user)
    plan = await service.plan(session, ws, PLUGIN, "remove", lang="en")
    await service.apply(
        session, ws, user, PLUGIN, "remove", commit=plan.commit, token=plan.sync.token, lang="en", is_owner=True
    )
    assert await plugin_store.get_record(session, ws, PLUGIN, "notes", "a") is None
    assert (await client.get(base, headers=auth_headers)).status_code == 404
