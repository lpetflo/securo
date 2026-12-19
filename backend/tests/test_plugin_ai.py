"""AI completions for plugins on the workspace's own agents (ADR 0097)."""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models.agent import Agent
from app.agents.models.conversation import Conversation, Message
from app.agents.models.usage import LlmUsage
from app.agents.providers.base import ChatChunk, Usage
from app.core.rate_limit import plugin_ai_rate_limit
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services import access_token_service
from tests.test_agents_executor import _ScriptedProvider

PLUGIN = "acme/ledger"


def _reply(text: str, *, in_tokens: int = 10, out_tokens: int = 3) -> list[ChatChunk]:
    return [
        ChatChunk(type="text_delta", text=text),
        ChatChunk(type="usage", usage=Usage(input_tokens=in_tokens, output_tokens=out_tokens)),
        ChatChunk(type="finish", finish_reason="stop"),
    ]


async def _agent(session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID, **over) -> Agent:
    agent = Agent(
        id=uuid.uuid4(),
        user_id=user_id,
        workspace_id=workspace_id,
        name=over.pop("name", "Analyst"),
        system_prompt=over.pop("system_prompt", "You are precise."),
        provider="openai",
        model="gpt-4o-mini",
        temperature=0.2,
        **over,
    )
    session.add(agent)
    await session.commit()
    return agent


async def _token(session, workspace_id, user_id, scopes, *, plugin_id=PLUGIN) -> str:
    _, raw = await access_token_service.create_token(
        session,
        workspace_id=workspace_id,
        user_id=user_id,
        can_write=True,
        name="plugin ai",
        scopes=scopes,
        expires_in_days=None,
        plugin_id=plugin_id,
    )
    return raw


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    monkeypatch.setattr(plugin_ai_rate_limit, "max_requests", 0)


async def test_plugin_completion_uses_the_agent_provider_records_usage_and_keeps_no_chat(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    ws = test_workspace.id
    agent = await _agent(session, ws, test_user.id, is_default=True)
    provider = _ScriptedProvider([_reply("<reasoning>hmm</reasoning>{\"ok\": true}", in_tokens=12, out_tokens=4)])
    monkeypatch.setattr("app.agents.runtime.executor._provider_for", lambda a: provider)
    raw = await _token(session, ws, test_user.id, ["ai:write"])

    response = await client.post(
        "/api/plugin-ai/complete",
        headers={"Authorization": f"Bearer {raw}"},
        json={"system": "Answer with JSON only.", "prompt": "Categorize transaction 1", "temperature": 0.0},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == '{"ok": true}'
    assert body["agent_id"] == str(agent.id) and body["agent_name"] == "Analyst"
    assert body["usage"] == {"input_tokens": 12, "output_tokens": 4}
    assert "provider" not in body and "model" not in body

    sent = provider.requests[0]
    assert [m.role for m in sent] == ["system", "user"]
    assert "You are precise." in sent[0].content and "Answer with JSON only." in sent[0].content
    assert sent[1].content == "Categorize transaction 1"

    usage = (await session.scalars(select(LlmUsage))).all()
    assert len(usage) == 1
    row = usage[0]
    assert row.kind == "plugin" and row.agent_id == agent.id and row.user_id == test_user.id
    assert (row.input_tokens, row.output_tokens) == (12, 4)

    # A completion is not a conversation: nothing to list, nothing to continue.
    assert (await session.scalars(select(Conversation))).all() == []
    assert (await session.scalars(select(Message))).all() == []


async def test_plugin_completion_uses_the_default_agent_when_not_named(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    ws = test_workspace.id
    named = await _agent(session, ws, test_user.id, name="Alpha", is_default=False)
    preferred = await _agent(session, ws, test_user.id, name="Zeta", is_default=True)
    provider = _ScriptedProvider([_reply("done")])
    monkeypatch.setattr("app.agents.runtime.executor._provider_for", lambda a: provider)
    raw = await _token(session, ws, test_user.id, ["ai:write"])

    response = await client.post(
        "/api/plugin-ai/complete",
        headers={"Authorization": f"Bearer {raw}"},
        json={"prompt": "hello"},
    )
    assert response.status_code == 200
    assert response.json()["agent_id"] == str(preferred.id) and named.id != preferred.id

    explicit = await client.post(
        "/api/plugin-ai/complete",
        headers={"Authorization": f"Bearer {raw}"},
        json={"agent_id": str(named.id), "prompt": "hello"},
    )
    assert explicit.status_code == 200 and explicit.json()["agent_id"] == str(named.id)


async def test_plugin_ai_scopes_are_enforced(session: AsyncSession, client: AsyncClient, test_user: User, test_workspace):
    ws = test_workspace.id
    await _agent(session, ws, test_user.id)
    read_only = await _token(session, ws, test_user.id, ["ai:read"])
    other = await _token(session, ws, test_user.id, ["transactions:read"])
    r = {"Authorization": f"Bearer {read_only}"}
    o = {"Authorization": f"Bearer {other}"}
    assert (await client.get("/api/plugin-ai/agents", headers=r)).status_code == 200
    assert (await client.post("/api/plugin-ai/complete", headers=r, json={"prompt": "x"})).status_code == 403
    assert (await client.get("/api/plugin-ai/agents", headers=o)).status_code == 403
    assert (await client.post("/api/plugin-ai/complete", headers=o, json={"prompt": "x"})).status_code == 403


async def test_agents_list_returns_only_the_callers_own_agents(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace
):
    ws = test_workspace.id
    mine = await _agent(session, ws, test_user.id, name="Mine", is_default=False)
    other_user = User(id=uuid.uuid4(), email="other-agent-owner@example.com", hashed_password="x", is_active=True, is_verified=True)
    session.add(other_user)
    await session.flush()
    session.add(WorkspaceMember(id=uuid.uuid4(), workspace_id=ws, user_id=other_user.id, role="editor"))
    await session.commit()
    theirs = await _agent(session, ws, other_user.id, name="Theirs")
    await _agent(session, ws, test_user.id, name="Archived", is_archived=True)

    raw = await _token(session, ws, test_user.id, ["ai:write"])
    headers = {"Authorization": f"Bearer {raw}"}
    listed = await client.get("/api/plugin-ai/agents", headers=headers)
    assert listed.status_code == 200
    body = listed.json()
    assert body["managed"] is False
    assert [a["id"] for a in body["agents"]] == [str(mine.id)]
    assert body["agents"][0]["model"] == "gpt-4o-mini"

    # Another member's agent is not found, never run on their key.
    response = await client.post(
        "/api/plugin-ai/complete", headers=headers, json={"agent_id": str(theirs.id), "prompt": "x"}
    )
    assert response.status_code == 404


async def test_no_agent_configured_is_a_clear_conflict(session: AsyncSession, client: AsyncClient, test_user: User, test_workspace):
    raw = await _token(session, test_workspace.id, test_user.id, ["ai:write"])
    response = await client.post(
        "/api/plugin-ai/complete", headers={"Authorization": f"Bearer {raw}"}, json={"prompt": "x"}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_agent"


async def test_prompt_limits_and_provider_errors_are_safe(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    ws = test_workspace.id
    agent = await _agent(session, ws, test_user.id)
    raw = await _token(session, ws, test_user.id, ["ai:write"])
    headers = {"Authorization": f"Bearer {raw}"}

    too_long = await client.post("/api/plugin-ai/complete", headers=headers, json={"prompt": "x" * 48001})
    assert too_long.status_code == 422
    extra = await client.post(
        "/api/plugin-ai/complete", headers=headers, json={"prompt": "x", "model": "steal"}
    )
    assert extra.status_code == 422

    class Broken(_ScriptedProvider):
        async def chat_stream(self, messages, *, model, tools=None, temperature=0.4, max_tokens=None):
            from app.agents.providers.base import LLMAuthError

            raise LLMAuthError("bad key sk-secret-value")
            yield  # pragma: no cover

    monkeypatch.setattr("app.agents.runtime.executor._provider_for", lambda a: Broken([]))
    failed = await client.post(
        "/api/plugin-ai/complete", headers=headers, json={"agent_id": str(agent.id), "prompt": "x"}
    )
    assert failed.status_code == 502
    detail = failed.json()["detail"]
    assert detail["code"] == "auth"
    assert (await session.scalars(select(LlmUsage))).all() == []


class _SlowProvider(_ScriptedProvider):
    """One scripted turn, held back for `delay` seconds."""

    def __init__(self, turns: list[list[ChatChunk]], *, delay: float):
        super().__init__(turns)
        self.delay = delay

    async def chat_stream(  # type: ignore[override]
        self, messages, *, model, tools=None, temperature=0.4, max_tokens=None
    ) -> AsyncIterator[ChatChunk]:
        await asyncio.sleep(self.delay)
        async for chunk in super().chat_stream(messages, model=model, tools=tools, temperature=temperature, max_tokens=max_tokens):
            yield chunk


async def test_plugin_completion_timeout_can_be_requested_and_is_clamped(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    ws = test_workspace.id
    await _agent(session, ws, test_user.id, is_default=True)
    raw = await _token(session, ws, test_user.id, ["ai:write"])
    headers = {"Authorization": f"Bearer {raw}"}

    for bad in ({"prompt": "x", "timeout_seconds": 5}, {"prompt": "x", "timeout_seconds": 5000}):
        assert (await client.post("/api/plugin-ai/complete", headers=headers, json=bad)).status_code == 422

    # A provider slower than the requested timeout ends the call, not the run.
    monkeypatch.setattr("app.agents.runtime.executor._provider_for", lambda a: _SlowProvider([_reply("done")], delay=12))
    timed_out = await client.post("/api/plugin-ai/complete", headers=headers, json={"prompt": "x", "timeout_seconds": 10})
    assert timed_out.status_code == 504
    assert timed_out.json()["detail"]["code"] == "timeout"

    # The same provider finishes inside a longer requested timeout.
    fast = await client.post("/api/plugin-ai/complete", headers=headers, json={"prompt": "x", "timeout_seconds": 60})
    assert fast.status_code == 200 and fast.json()["text"] == "done"


async def test_plugin_completion_timeout_follows_the_instance_setting(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    from app.agents.services import plugin_ai_service
    from app.core.config import get_settings

    ws = test_workspace.id
    await _agent(session, ws, test_user.id, is_default=True)
    raw = await _token(session, ws, test_user.id, ["ai:write"])
    headers = {"Authorization": f"Bearer {raw}"}
    monkeypatch.setattr(
        plugin_ai_service,
        "get_settings",
        lambda: get_settings().model_copy(update={"plugin_ai_timeout_seconds": 10}),
    )

    monkeypatch.setattr("app.agents.runtime.executor._provider_for", lambda a: _SlowProvider([_reply("done")], delay=12))
    timed_out = await client.post("/api/plugin-ai/complete", headers=headers, json={"prompt": "x"})
    assert timed_out.status_code == 504 and timed_out.json()["detail"]["code"] == "timeout"

    monkeypatch.setattr(
        plugin_ai_service,
        "get_settings",
        lambda: get_settings().model_copy(update={"plugin_ai_timeout_seconds": 60}),
    )
    fast = await client.post("/api/plugin-ai/complete", headers=headers, json={"prompt": "x"})
    assert fast.status_code == 200 and fast.json()["text"] == "done"


async def test_plugin_completions_count_toward_the_monthly_assistant_quota(
    session: AsyncSession, client: AsyncClient, test_user: User, test_workspace, monkeypatch
):
    ws = test_workspace.id
    agent = await _agent(session, ws, test_user.id)
    from app.core import app_clock
    from app.services import quota_service as quota

    today = app_clock.app_today()
    session.add(
        LlmUsage(
            user_id=test_user.id, agent_id=agent.id, provider="openai", model="gpt-4o-mini",
            kind="plugin", input_tokens=1, output_tokens=1,
        )
    )
    await session.commit()
    assert await quota.count_plugin_completions(session, test_user.id, today=today) == 1
    assert await quota.count_plugin_completions(session, test_user.id, today=date(2000, 1, 1)) == 0

    # On a managed instance the quota gate sees plugin completions too.
    monkeypatch.setattr(quota, "enforced", lambda: True)

    async def fake_limits(*args, **kwargs):
        return {quota.ASSISTANT_MESSAGES: 1}, None

    monkeypatch.setattr(quota, "effective_limits", fake_limits)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await quota.check_assistant_message(session, ws, instance_llm=True)
    assert exc.value.status_code == 403
    detail = exc.value.detail
    assert isinstance(detail, dict) and detail["code"] == "quota_exceeded"
