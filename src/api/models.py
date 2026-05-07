"""Pydantic models for the Agent Skill Platform API.

See docs/csip-protocol.md for the protocol contract.
"""

from pydantic import BaseModel, Field
from typing import Any, Optional
from datetime import datetime


class SkillRunRequest(BaseModel):
    topic: str = Field(..., max_length=4000, description="用户输入的任务描述")


class ArtifactInfo(BaseModel):
    type: str
    artifact_id: Optional[str] = None
    title: Optional[str] = None
    payload: Optional[dict[str, Any]] = None


class SessionState(BaseModel):
    """Normalized workflow state. Skills emit it via `report_session_state`."""

    stage_id: Optional[str] = None
    stage_label: Optional[str] = None
    gate_id: Optional[str] = None
    gate_label: Optional[str] = None
    status: str = "unstructured"
    user_action_required: str = "none"
    blocking_reason: Optional[str] = None
    summary: Optional[str] = None
    is_final: bool = False


class ResourceInfo(BaseModel):
    resource_id: str = Field(..., description="资源 ID (16 位 hex hash)")
    role: str = Field(..., description="角色: artifact=Skill 报告的产物, attachment=运行时捕获的文件")
    filename: str = Field(..., description="原始文件名")
    media_type: str = Field(..., description="MIME 类型")


class SkillRunResponse(BaseModel):
    session_id: str = Field(..., description="会话 ID")
    message: str = Field(default="", description="用户可见的回复正文（clean summary，不含路径）")
    response: str = Field(default="", description="DEPRECATED: alias of `message`, will be removed in v0.2")
    skill_loaded: bool = Field(False, description="是否成功触发了 Skill")
    done: bool = Field(False, description="alias of `session_state.status == 'completed'`")
    protocol_compliance: str = Field("unstructured", description="`structured` if CSIP tool call was observed")
    session_state: Optional[SessionState] = None
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    resources: list[ResourceInfo] = Field(
        default_factory=list,
        description="本次会话产生的外部资源（artifact/attachment），通过 /api/v1/resources/{resource_id} 下载",
    )
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None


class ChatRequest(BaseModel):
    feedback: str = Field(..., max_length=4000, description="用户反馈或后续指令")


class ChatResponse(BaseModel):
    session_id: str = Field(..., description="会话 ID")
    message: str = Field(..., description="用户可见的回复正文（clean summary，不含路径）")
    response: str = Field(..., description="DEPRECATED: alias of `message`, will be removed in v0.2")
    done: bool = Field(False, description="alias of `session_state.status == 'completed'`")
    protocol_compliance: str = Field("unstructured")
    session_state: SessionState
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    resources: list[ResourceInfo] = Field(
        default_factory=list,
        description="本次对话产生的外部资源（artifact/attachment），通过 /api/v1/resources/{resource_id} 下载",
    )
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None


class SessionInfo(BaseModel):
    session_id: str
    skill_name: str
    project_name: Optional[str]
    model: Optional[str]
    created_at: datetime
    last_active_at: datetime
    status: str = "active"  # active, completed, closed
    session_state: Optional[SessionState] = None


# ---------------------------------------------------------------------------
# Run models (async, stateless — caller manages conversation context)
# ---------------------------------------------------------------------------

class RunStartRequest(BaseModel):
    topic: str = Field(..., max_length=4000, description="用户输入的任务描述")
    project_name: str = Field(default="datavibe", description="项目名称")


class RunStartResponse(BaseModel):
    run_id: str
    status: str = Field(default="queued", description="初始状态，始终为 queued")


class RunStatusResponse(BaseModel):
    run_id: str
    status: str  # queued | running | done | error | cancelled
    result: Optional[dict] = Field(default=None, description="done=true 时返回完整执行结果")
    error: Optional[str] = None
    updated_at: Optional[str] = None


class RunContinueRequest(BaseModel):
    feedback: str = Field(..., max_length=4000, description="用户反馈或后续指令")


class RunContinueResponse(BaseModel):
    run_id: str
    status: str = Field(default="queued")
