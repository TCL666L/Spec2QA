from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agentflow.research_schema import FileInfo, Plan, Source, Verification

Mode = Literal['chat', 'browser', 'smart', 'qa', 'qa_run', 'feishu_group']
Status = Literal['queued', 'running', 'succeeded', 'partial', 'failed']
Channel = Literal['web', 'dingtalk', 'feishu']
DeliveryState = Literal['pending', 'sent', 'partial', 'failed', 'interrupted', 'local']


class TaskInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')

    prompt: str = Field(min_length=1, max_length=4000)
    mode: Mode = 'chat'
    knowledge_base_id: UUID | None = None
    document_id: UUID | None = None


class TaskSummary(BaseModel):
    id: UUID
    prompt: str
    mode: Mode
    channel: Channel
    status: Status
    created_at: datetime
    updated_at: datetime


class PlatformDelivery(BaseModel):
    state: DeliveryState
    error: str | None = None


class TaskDetail(TaskSummary):
    result: str | None = None
    error: str | None = None
    screenshot_count: int = 0
    knowledge_base_id: UUID | None = None
    document_id: UUID | None = None
    plan: Plan | None = None
    sources: list[Source] = Field(default_factory=list)
    verification: Verification | None = None
    files: list[FileInfo] = Field(default_factory=list)
    platform_delivery: PlatformDelivery | None = None


class TaskEvent(BaseModel):
    id: int
    type: Literal['status', 'step', 'token', 'browser', 'screenshot', 'agent', 'tool', 'plan', 'sources', 'verification', 'file', 'platform']
    data: dict
    created_at: datetime
