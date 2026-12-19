"""Schemas for the plugin AI completion endpoint (ADR 0097)."""
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class PluginAgentRead(BaseModel):
    id: uuid.UUID
    name: str
    model: Optional[str] = None
    is_default: bool = False


class PluginAgentsRead(BaseModel):
    managed: bool = Field(description="On a managed instance, the workspace's assistant answers plugin completions.")
    agents: list[PluginAgentRead] = []


class PluginCompleteRequest(BaseModel):
    agent_id: Optional[uuid.UUID] = Field(
        default=None, description="Which agent answers; left out, the caller's default agent (or the managed assistant)."
    )
    system: Optional[str] = Field(default=None, max_length=8000, description="Extra instructions after the agent's prompt.")
    prompt: str = Field(min_length=1, max_length=48000)
    max_output_tokens: Optional[int] = Field(default=None, ge=1, le=8192)
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    timeout_seconds: Optional[int] = Field(
        default=None,
        ge=10,
        le=600,
        description="How long this one completion may take; left out, the instance setting decides.",
    )

    model_config = ConfigDict(extra="forbid")


class PluginCompletionUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class PluginCompleteResponse(BaseModel):
    text: str
    agent_id: uuid.UUID
    agent_name: str
    usage: PluginCompletionUsage
    latency_ms: int
