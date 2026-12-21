"""Task runner adapted from Agent Service Toolkit's agent.astream service loop (MIT)."""

import asyncio
import logging
from contextlib import aclosing
from dataclasses import replace
from time import monotonic
from uuid import UUID

from openai import APIConnectionError, APIStatusError

from agentflow.agents.smart import build_smart_workflow
from agentflow.agents.test_design import build_test_design
from agentflow.agents.workflow import build_workflow
from agentflow.core.llm import TaskError
from agentflow.integrations.messages import IncomingMessage
from agentflow.knowledge import KnowledgeService
from agentflow.qa_browser import authorized_target
from agentflow.qa_page import authorized_url
from agentflow.qa_schema import QAInput
from agentflow.qa_store import QAStore
from agentflow.schemas import Status, TaskDetail
from agentflow.settings import Settings
from agentflow.storage import TaskStore

logger = logging.getLogger(__name__)


def model_error(error: Exception) -> str:
    if isinstance(error, TaskError):
        return str(error)
    if isinstance(error, TimeoutError):
        return '执行超时。请缩小任务范围或检查模型连接。'
    if isinstance(error, APIConnectionError):
        return '无法连接模型服务，请检查网络及 Base URL。'
    if isinstance(error, APIStatusError):
        return f'模型服务返回 HTTP {error.status_code}，请检查 API Key、模型名及额度。'
    return '执行失败，请检查模型配置和运行环境。'


class TaskRunner:
    def __init__(self, store: TaskStore, settings: Settings, knowledge: KnowledgeService):
        self.store = store
        self.settings = settings
        self.knowledge = knowledge
        self.qa = QAStore(store)
        self.active: set[asyncio.Task] = set()
        self.slots = asyncio.Semaphore(2)
        self.secrets = tuple({value.get_secret_value() for value in (
            settings.deepseek_api_key, settings.compatible_api_key,
            settings.github_api_token, settings.tavily_api_key, settings.kb_embedding_api_key,
            settings.feishu_app_id, settings.feishu_app_secret,
        ) if value.get_secret_value().strip()})

    def redact(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, '[已隐藏]')
        return text

    async def submit(self, message: IncomingMessage, *, group_origin: tuple[UUID, dict] | None = None) -> TaskDetail:
        if message.task.mode == 'feishu_group':
            raise TaskError('请通过飞书平台接入页面创建群消息任务。')
        if message.task.mode == 'qa_run':
            raise TaskError('请在测试工作台选择已确认的执行计划。')
        if message.task.mode == 'qa':
            if message.qa is None or message.channel != 'web':
                raise TaskError('请通过测试设计工作台创建任务。')
            validate = authorized_url if message.qa.dynamic else authorized_target
            target = validate(message.qa.target, self.settings)
            if self.redact(target) != target:
                raise TaskError('网址包含敏感配置。')
            qa = message.qa.model_copy(update={'target': target, 'prompt': self.redact(message.qa.prompt)})
            message = replace(message, qa=qa)
        if message.task.knowledge_base_id:
            if message.task.mode not in ('smart', 'qa'):
                raise TaskError('知识库可在智能任务模式中使用。')
            await self.knowledge.check_scope(message.task.knowledge_base_id, message.task.document_id)
        elif message.task.document_id:
            raise TaskError('请选择文档对应的知识库。')
        clean_input = message.task.model_copy(update={'prompt': self.redact(message.task.prompt)})
        task = await self.store.create(replace(message, task=clean_input), group_origin=group_origin)
        future = asyncio.create_task(self.run(task, allow_browser=message.allow_browser))
        self.active.add(future)
        future.add_done_callback(self.active.discard)
        return task

    async def close(self) -> None:
        active = list(self.active)
        for future in active:
            future.cancel()
        await asyncio.gather(*active, return_exceptions=True)

    async def run(self, task: TaskDetail, *, allow_browser: bool = True) -> None:
        try:
            async with self.slots:
                await self.store.set_status(task.id, 'running')
                timeout = self.settings.smart_timeout_seconds if task.mode in ('smart', 'qa') else self.settings.task_timeout_seconds
                async with asyncio.timeout(timeout):
                    if task.mode == 'smart' and not allow_browser:
                        result, outcome = await self.stream_graph(task, allow_browser=False)
                    else:
                        result, outcome = await self.stream_graph(task)
                await self.store.set_status(task.id, outcome, result=self.redact(result))
        except asyncio.CancelledError:
            await self.store.set_status(task.id, 'failed', error='服务已关闭，执行中断。')
            raise
        except Exception as error:
            logger.warning('Task %s ended with %s', task.id, type(error).__name__)
            detail = await self.store.get(task.id) if task.mode == 'smart' else None
            has_progress = detail is not None and bool(detail.sources or detail.files or detail.verification)
            await self.store.set_status(task.id, 'partial' if has_progress else 'failed', error=model_error(error))

    async def stream_graph(self, task: TaskDetail, *, allow_browser: bool = True) -> tuple[str, Status]:
        directory = self.settings.data_dir / 'browser' / str(task.id)
        graph = (build_smart_workflow(self.settings, directory, self.redact, self.knowledge,
                                     task.knowledge_base_id, task.document_id, allow_browser=allow_browser) if task.mode == 'smart'
                 else build_workflow(self.settings, directory, self.redact))
        qa_request = None
        evidence = None
        if task.mode == 'qa':
            stored = await self.qa.get(task.id)
            qa_request = QAInput.model_validate(stored['request'])
            graph = build_test_design(self.settings, qa_request, self.knowledge, directory, self.redact)
        result = ''
        outcome: Status = 'succeeded'
        token_buffer = ''
        last_flush = monotonic()
        keep = max(map(len, self.secrets), default=1) - 1
        async with aclosing(graph.astream(
            {'prompt': task.prompt, 'mode': task.mode}, config={'recursion_limit': 12},
            stream_mode=['updates', 'custom'], subgraphs=True,
        )) as stream:
            async for _, mode, event in stream:
                if mode == 'custom':
                    kind, data = event
                    if kind == 'screenshot':
                        await self.store.screenshot(task.id, data['step'], data['png'])
                    elif kind == 'file':
                        await self.store.save_file(task.id, data['format'], data['name'], data['contents'])
                    elif kind == 'token':
                        token_buffer = self.redact(token_buffer + data['text'])
                        if len(token_buffer) > keep and monotonic() - last_flush >= 0.25:
                            cut = len(token_buffer) - keep
                            await self.store.event(task.id, 'token', {'text': token_buffer[:cut]})
                            token_buffer = token_buffer[cut:]
                            last_flush = monotonic()
                    else:
                        await self.store.event(task.id, kind, data)
                elif 'summarize' in event:
                    result = event['summarize']['result']
                elif 'report' in event:
                    result = event['report']['result']
                    outcome = event['report']['outcome']
                elif qa_request and (update := event.get('requirement') or event.get('explorer')):
                    evidence = update['evidence']
                    await self.qa.save_evidence(task.id, evidence)
                elif qa_request and 'test_review' in event:
                    update = event['test_review']
                    await self.qa.save_versions(task.id, qa_request, evidence, update['revisions'], '初始生成', 0)
                    result, outcome = update['result'], update['outcome']
        if token_buffer:
            await self.store.event(task.id, 'token', {'text': token_buffer})
        if not result:
            raise TaskError('工作流未返回结果。')
        return result, outcome
