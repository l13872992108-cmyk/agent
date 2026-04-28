"""Pydantic models for the Agent Skill Platform API."""

from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime


class SkillRunRequest(BaseModel):
    topic: str = Field(..., description="用户输入的任务描述")


class SkillRunResponse(BaseModel):
    session_id: str = Field(..., description="会话 ID，用于后续交互")
    response: str = Field(..., description="AI 回复内容")
    skill_loaded: bool = Field(False, description="是否成功触发了 Skill")
    done: bool = Field(False, description="是否已输出 [SKILL_DONE]")
    duration_ms: Optional[int] = Field(None, description="响应耗时（毫秒）")
    cost_usd: Optional[float] = Field(None, description="调用成本（美元）")


class ChatRequest(BaseModel):
    feedback: str = Field(..., description="用户反馈或后续指令")


class ChatResponse(BaseModel):
    response: str = Field(..., description="AI 回复内容")
    done: bool = Field(False, description="是否已输出 [SKILL_DONE]")
    duration_ms: Optional[int] = Field(None, description="响应耗时（毫秒）")
    cost_usd: Optional[float] = Field(None, description="调用成本（美元）")


class SessionInfo(BaseModel):
    session_id: str
    skill_name: str
    project_name: Optional[str]
    model: Optional[str]
    created_at: datetime
    last_active_at: datetime
    status: str = "active"  # active, completed, closed
