"""One-shot AI completions for plugins, through the workspace's own AI agents (ADR 0097).

A plugin with the `ai:write` scope asks Securo to run a text completion on
one of the workspace's agents: the agent's provider connection and model
answer it, with the agent's system prompt followed by the plugin's. Nothing
is persisted as a conversation, no tools are offered, and on a managed
instance only the workspace's assistant runs and provider details stay
hidden. Usage is recorded and counts toward the monthly assistant quota.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.services import managed_assistant, usage_service
from app.core.config import get_settings

logger = logging.getLogger("app.agents.plugin_ai")

#: How long one completion may take when the caller doesn't ask for a different
#: one; the runner action calling it waits longer. The instance setting
#: `PLUGIN_AI_TIMEOUT_SECONDS` replaces it, and a plugin may request another
#: bound between the two constants below.
COMPLETION_TIMEOUT_SECONDS = 45
MIN_COMPLETION_TIMEOUT_SECONDS = 10
MAX_COMPLETION_TIMEOUT_SECONDS = 600
#: Usage kind in `agent_llm_usage` (column holds 20 characters).
USAGE_KIND = "plugin"
MAX_SYSTEM_CHARS = 8000
MAX_PROMPT_CHARS = 48000

# What a managed instance's users see when the provider fails (ADR 0064).
_MANAGED_UNAVAILABLE = "The assistant is not available right now. Try again in a moment."


class PluginAIError(Exception):
    """A completion that can't run or failed; `status_code` is the HTTP answer."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class AgentChoice:
    id: uuid.UUID
    name: str
    model: Optional[str]
    is_default: bool


@dataclass(frozen=True)
class Completion:
    text: str
    agent_id: uuid.UUID
    agent_name: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


async def _owned_agents(session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> list[Any]:
    """The caller's own agents here: an agent runs on its creator's connection and key."""
    from app.agents.models.agent import Agent

    return list(
        (
            await session.scalars(
                select(Agent)
                .where(
                    Agent.workspace_id == workspace_id,
                    Agent.user_id == user_id,
                    Agent.is_archived.is_(False),
                    Agent.is_managed.is_(False),
                )
                .order_by(Agent.is_default.desc(), Agent.name)
            )
        ).all()
    )


async def available_agents(session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> list[AgentChoice]:
    """Agents this person may use for a plugin completion, without creating any."""
    if managed_assistant.managed_assistant_enabled():
        agent = await managed_assistant.get_managed_assistant(session, workspace_id)
        if agent is None:
            return []
        return [AgentChoice(agent.id, agent.name, None, True)]
    return [
        AgentChoice(agent.id, agent.name, agent.model, bool(agent.is_default))
        for agent in await _owned_agents(session, workspace_id, user_id)
    ]


async def _resolve_agent(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID, agent_id: Optional[uuid.UUID]
) -> Any:
    from app.agents.models.agent import Agent
    from app.models.workspace import Workspace

    if managed_assistant.managed_assistant_enabled():
        workspace = await session.get(Workspace, workspace_id)
        if workspace is None:
            raise PluginAIError("workspace_not_found", "Workspace not found", 404)
        if agent_id is not None:
            agent = await session.scalar(
                select(Agent).where(
                    Agent.id == agent_id, Agent.workspace_id == workspace_id, Agent.is_archived.is_(False)
                )
            )
            if agent is None:
                raise PluginAIError("agent_not_found", "Agent not found", 404)
            managed_assistant.refuse_other_agents_on_managed_instance(agent)
            return agent
        return await managed_assistant.ensure_managed_assistant(
            session, workspace_id, workspace.created_by_user_id or user_id
        )
    if agent_id is not None:
        agent = await session.scalar(
            select(Agent).where(
                Agent.id == agent_id, Agent.workspace_id == workspace_id, Agent.is_archived.is_(False)
            )
        )
        # Another member's agent runs on their key: never on someone else's call.
        if agent is None or agent.user_id != user_id or agent.is_managed:
            raise PluginAIError("agent_not_found", "Agent not found", 404)
        return agent
    agents = await _owned_agents(session, workspace_id, user_id)
    if not agents:
        raise PluginAIError(
            "no_agent", "No AI agent is available. Create an agent and connect an AI provider first.", 409
        )
    return agents[0]


def _strip_reasoning(text: str) -> str:
    """Drop a leading reasoning block local models sometimes put before the answer."""
    stripped = text.lstrip()
    for open_tag, close_tag in (("<think>", "</think>"), ("<reasoning>", "</reasoning>")):
        if stripped.startswith(open_tag) and close_tag in stripped:
            stripped = stripped.split(close_tag, 1)[1].lstrip()
    return stripped.strip()


async def complete(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    agent_id: Optional[uuid.UUID],
    system: Optional[str],
    prompt: str,
    max_output_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    timeout_seconds: Optional[int] = None,
) -> Completion:
    """Run one completion; raises PluginAIError, or the quota 403 from `check_assistant_message`."""
    from app.agents.providers.base import ChatMessage, LLMError
    from app.agents.runtime.executor import (
        _MANAGED_UNAVAILABLE as MANAGED_MESSAGE,
        _classify_error,
        _provider_and_model_for,
        uses_instance_connection,
    )
    from app.services import quota_service

    if len(prompt) > MAX_PROMPT_CHARS:
        raise PluginAIError("prompt_too_long", f"A prompt holds at most {MAX_PROMPT_CHARS} characters", 422)
    if system is not None and len(system) > MAX_SYSTEM_CHARS:
        raise PluginAIError("system_too_long", f"System instructions hold at most {MAX_SYSTEM_CHARS} characters", 422)

    agent = await _resolve_agent(session, workspace_id, user_id, agent_id)
    agent_row_id, agent_name, agent_user_id = agent.id, agent.name, agent.user_id
    managed = bool(agent.is_managed)

    if managed:
        # The workspace's assistant acts for the workspace's creator; if they can
        # no longer write here, the completion stops, as for category fallback.
        from app.services.category_fallback_service import _creator_refusal

        refusal = await _creator_refusal(session, workspace_id, agent_user_id)
        if refusal:
            raise PluginAIError("agent_unavailable", refusal, 409)

    instance_llm = await uses_instance_connection(session, agent)
    await quota_service.check_assistant_message(session, workspace_id, instance_llm=instance_llm)

    provider, model = await _provider_and_model_for(session, agent)
    if not model:
        raise PluginAIError("no_model", "No model is configured for this AI agent.", 409)

    parts = [p.strip() for p in (agent.system_prompt or "", system or "") if p and p.strip()]
    messages = []
    if parts:
        messages.append(ChatMessage(role="system", content="\n\n".join(parts)))
    messages.append(ChatMessage(role="user", content=prompt))
    if temperature is not None:
        effective_temperature = temperature
    elif managed:
        effective_temperature = managed_assistant.managed_temperature()
    else:
        effective_temperature = float(agent.temperature if agent.temperature is not None else 0.4)

    timeout = get_settings().plugin_ai_timeout_seconds
    if timeout_seconds is not None:
        timeout = max(MIN_COMPLETION_TIMEOUT_SECONDS, min(int(timeout_seconds), MAX_COMPLETION_TIMEOUT_SECONDS))

    started = time.monotonic()
    try:
        response = await asyncio.wait_for(
            provider.chat(messages, model=model, temperature=effective_temperature, max_tokens=max_output_tokens),
            timeout=timeout,
        )
    except (asyncio.TimeoutError, TimeoutError) as exc:
        logger.warning("plugin AI completion timed out after %ss", timeout)
        message = MANAGED_MESSAGE if managed else "The AI provider took too long to answer."
        raise PluginAIError("timeout", message, 504) from exc
    except LLMError as exc:
        code, detail = _classify_error(exc)
        logger.warning("plugin AI completion failed (%s): %s", code, detail)
        message = MANAGED_MESSAGE if managed else detail[:1000]
        raise PluginAIError(code, message, 429 if code == "rate_limit" else 502) from exc
    except Exception as exc:  # noqa: BLE001 - every provider failure becomes a safe error
        logger.exception("plugin AI completion failed")
        message = MANAGED_MESSAGE if managed else "The AI provider call failed."
        raise PluginAIError("unknown", message, 502) from exc
    latency_ms = int((time.monotonic() - started) * 1000)

    usage = getattr(response, "usage", None)
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    try:
        await usage_service.record_usage(
            session,
            user_id=agent_user_id,
            agent_id=agent_row_id,
            conversation_id=None,
            message_id=None,
            provider=getattr(provider, "name", "") or "",
            model=model,
            kind=USAGE_KIND,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )
    except Exception:  # noqa: BLE001 - the answer is still good without the usage row
        logger.exception("plugin AI completion: could not record usage")
        await session.rollback()

    return Completion(
        text=_strip_reasoning(response.content or ""),
        agent_id=agent_row_id,
        agent_name=agent_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
    )
