"""AI completions for plugins, on the workspace's own agents (ADR 0097).

Mounted only while AGENTS_ENABLED is on. Access tokens reach it with the
`ai:write` scope (or `ai:read` for the agent list); a plugin's action token
carries the scope only when the manifest declared it. Session users can
call it too. On a managed instance only the workspace's assistant answers
and the provider and model are never exposed.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.schemas.plugin_ai import (
    PluginAgentRead,
    PluginAgentsRead,
    PluginCompleteRequest,
    PluginCompleteResponse,
    PluginCompletionUsage,
)
from app.agents.services import managed_assistant, plugin_ai_service
from app.agents.services.plugin_ai_service import PluginAIError
from app.core.database import get_async_session
from app.core.feature_flags import feature_flag
from app.core.rate_limit import plugin_ai_rate_limit
from app.core.workspace_context import WorkspaceContext, current_workspace, current_writable_workspace


def _available() -> None:
    if not feature_flag("AGENTS_ENABLED"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agents are not enabled")


router = APIRouter(prefix="/api/plugin-ai", tags=["plugin-ai"], dependencies=[Depends(_available)])


@router.get("/agents", response_model=PluginAgentsRead)
async def list_agents(
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Agents a plugin may ask here: the caller's own, or the managed assistant."""
    agents = await plugin_ai_service.available_agents(session, ctx.workspace.id, ctx.user_id)
    return PluginAgentsRead(
        managed=managed_assistant.managed_assistant_enabled(),
        agents=[
            PluginAgentRead(id=a.id, name=a.name, model=a.model, is_default=a.is_default) for a in agents
        ],
    )


@router.post("/complete", response_model=PluginCompleteResponse, dependencies=[Depends(plugin_ai_rate_limit)])
async def complete(
    body: PluginCompleteRequest,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Run one completion; the agent's provider answers, no conversation is kept."""
    try:
        result = await plugin_ai_service.complete(
            session,
            workspace_id=ctx.workspace.id,
            user_id=ctx.user_id,
            agent_id=body.agent_id,
            system=body.system,
            prompt=body.prompt,
            max_output_tokens=body.max_output_tokens,
            temperature=body.temperature,
            timeout_seconds=body.timeout_seconds,
        )
    except PluginAIError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
        )
    return PluginCompleteResponse(
        text=result.text,
        agent_id=result.agent_id,
        agent_name=result.agent_name,
        usage=PluginCompletionUsage(input_tokens=result.input_tokens, output_tokens=result.output_tokens),
        latency_ms=result.latency_ms,
    )
