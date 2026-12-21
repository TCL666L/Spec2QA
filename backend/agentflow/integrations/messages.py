from dataclasses import dataclass
from typing import Protocol

from agentflow.core.llm import TaskError
from agentflow.qa_schema import QAInput
from agentflow.schemas import Channel, TaskDetail, TaskInput


@dataclass(frozen=True)
class PlatformReceipt:
    message_key: str
    actor_key: str
    max_concurrent: int
    user_hourly_limit: int
    hourly_limit: int


class DuplicateMessage(TaskError):
    pass


@dataclass(frozen=True)
class IncomingMessage:
    channel: Channel
    task: TaskInput
    receipt: PlatformReceipt | None = None
    qa: QAInput | None = None
    allow_browser: bool = True


class TaskIntake(Protocol):
    async def submit(self, message: IncomingMessage) -> TaskDetail: ...
