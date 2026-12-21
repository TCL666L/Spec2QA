"""FastAPI lifespan and SSE response adapted from Agent Service Toolkit (MIT)."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from time import monotonic
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import aiosqlite
from fastapi import APIRouter, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agentflow.agents.browser import get_browser_model
from agentflow.agents.office_files import MIME_TYPES
from agentflow.agents.test_design import build_test_design
from agentflow.core.llm import TaskError, get_model, get_profile
from agentflow.evaluation import EvaluationBusy, EvaluationService, RunInput
from agentflow.integrations.feishu.gateway import FeishuGateway
from agentflow.integrations.feishu.groups import GroupInput, GroupQA, GroupService
from agentflow.integrations.messages import IncomingMessage
from agentflow.knowledge import KnowledgeService
from agentflow.knowledge_parsing import MAX_UPLOAD, filename_and_format
from agentflow.qa_schema import EditRequest, Evidence, QAInput, Revision, VersionRequest
from agentflow.qa_execution import PlanRequest, RunRequest, pytest_script
from agentflow.qa_runs import ExecutionService
from agentflow.quality import AgentStudy, QualityService, SoftwareStudy, report_bytes
from agentflow.rag_schema import KnowledgeBase, KnowledgeDocument, KnowledgeInput
from agentflow.runner import TaskRunner, model_error
from agentflow.schemas import Mode, TaskDetail, TaskInput, TaskSummary
from agentflow.settings import Settings
from agentflow.storage import TaskStore


class BrowserProbe(BaseModel):
    reply: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        # Keep optional provider-side tracing disabled for local task data.
        import os

        os.environ['LANGSMITH_TRACING'] = 'false'
        os.environ['LANGCHAIN_TRACING_V2'] = 'false'
        async with aiosqlite.connect(settings.data_dir / 'agentflow.sqlite3') as db:
            store = TaskStore(db)
            await store.setup()
            knowledge = KnowledgeService(store, settings)
            await knowledge.setup()
            runner = TaskRunner(store, settings, knowledge)
            evaluation = EvaluationService(runner)
            await evaluation.setup()
            execution = ExecutionService(runner)
            await execution.setup()
            quality = QualityService(runner, execution)
            await quality.setup()
            feishu = FeishuGateway(runner)
            groups = GroupService(feishu, execution)
            await groups.setup()
            feishu.groups = groups
            app.state.store = store
            app.state.knowledge = knowledge
            app.state.runner = runner
            app.state.evaluation = evaluation
            app.state.execution = execution
            app.state.quality = quality
            app.state.feishu = feishu
            app.state.groups = groups
            feishu.start()
            try:
                yield
            finally:
                await groups.close()
                await feishu.close()
                await evaluation.close()
                await quality.close()
                await execution.close()
                await runner.close()
                await knowledge.close()

    app = FastAPI(title='Spec2QA', version='2.5.0', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', '[::1]'])
    router = APIRouter(prefix='/api')

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _error: RequestValidationError):
        return JSONResponse(status_code=422, content={'detail': '请求参数无效，请检查任务内容和格式。'})

    @app.exception_handler(TaskError)
    async def task_error(_request: Request, error: TaskError):
        return JSONResponse(status_code=400, content={'detail': str(error)})

    @router.get('/health')
    async def health(request: Request):
        await request.app.state.store.history(1, 0)
        return {'status': 'ok', 'database': 'sqlite', 'service': 'Spec2QA'}

    @router.get('/models')
    async def models():
        return {
            mode: {'configured': bool(profile.api_key.get_secret_value().strip()),
                   'provider': profile.provider, 'model': profile.model, 'key_name': profile.key_name}
            for mode in ('chat', 'browser', 'smart')
            for profile in (get_profile(settings, browser=mode == 'browser'),)
        }

    @router.get('/integrations')
    async def integrations(request: Request):
        return {'platforms': [request.app.state.feishu.status(), {
            'platform': 'dingtalk', 'configured': False, 'enabled': False, 'state': 'unsupported', 'bot_name': None,
            'error': None,
        }], 'recent': await request.app.state.store.recent_platform()}

    @router.get('/integrations/feishu/groups')
    async def feishu_groups(request: Request):
        groups = request.app.state.groups
        verified = await groups.verified()
        return {'groups': [{'key': key, 'label': f'授权群 {index}', 'verified': key in verified}
                           for index, key in enumerate(groups.groups(), 1)],
                'history': await groups.rows(), 'demo_kb': groups.gateway.demo_base is not None}

    @router.post('/integrations/feishu/groups/tasks', status_code=202)
    async def feishu_group_submit(payload: GroupInput, request: Request):
        return await request.app.state.groups.start(payload)

    @router.get('/integrations/feishu/groups/tasks/{task_id}')
    async def feishu_group_detail(task_id: UUID, request: Request):
        return await request.app.state.groups.detail(task_id)

    @router.post('/integrations/feishu/groups/tasks/{task_id}/qa', status_code=202)
    async def feishu_group_qa(task_id: UUID, payload: GroupQA, request: Request):
        return await request.app.state.groups.convert(task_id, payload)

    @router.post('/integrations/feishu/groups/tasks/{task_id}/runs/{run_id}/deliver')
    async def feishu_group_deliver(task_id: UUID, run_id: UUID, request: Request):
        await request.app.state.groups.deliver_report(task_id, run_id)
        return {'status': 'sent'}

    @router.post('/models/test')
    async def test_model(mode: Mode = 'chat'):
        profile = get_profile(settings, browser=mode == 'browser')
        try:
            profile.require_key()
            async with asyncio.timeout(settings.model_timeout_seconds + 5):
                if mode == 'browser':
                    from browser_use.llm.messages import UserMessage

                    response = await get_browser_model(settings).ainvoke(
                        [UserMessage(content='Return the string OK in the reply field.')], output_format=BrowserProbe,
                    )
                    reply = response.completion.reply
                else:
                    response = await get_model(profile, streaming=False).ainvoke([HumanMessage(content='Reply with OK.')])
                    reply = response.text
                if not reply.strip():
                    raise TaskError('模型返回了空响应。')
        except Exception as error:
            status = 400 if isinstance(error, TaskError) else 502
            raise HTTPException(status, model_error(error)) from None
        return {'status': 'ok', 'mode': mode, 'model': profile.model}

    @router.post('/tasks', response_model=TaskDetail, status_code=202)
    async def create_task(task: TaskInput, request: Request):
        return await request.app.state.runner.submit(IncomingMessage('web', task))

    @router.post('/qa', status_code=202, response_model=TaskDetail)
    async def create_qa(task: QAInput, request: Request):
        runner = request.app.state.runner
        intake = TaskInput(mode='qa', prompt=task.prompt, knowledge_base_id=task.knowledge_base_id,
                           document_id=task.document_id)
        return await runner.submit(IncomingMessage('web', intake, qa=task))

    @router.post('/qa/uploads', status_code=202, response_model=KnowledgeDocument)
    async def upload_requirement(request: Request, filename: str = Query(max_length=180)):
        name, suffix = filename_and_format(filename)
        if suffix not in {'.pdf', '.docx', '.txt', '.md'}:
            raise TaskError('测试需求文件支持 PDF、DOCX、TXT 和 MD。')
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(413, '单文件不得超过 10 MiB。')
            body.extend(chunk)
        if not body:
            raise TaskError('文件为空。')
        knowledge = request.app.state.knowledge
        name = request.app.state.runner.redact(name)
        base = await knowledge.create('测试需求 · ' + name[:65])
        try:
            return await knowledge.upload(base.id, name, suffix, bytes(body))
        except Exception:
            await knowledge.delete_base(base.id)
            raise

    @router.get('/qa/reviews')
    async def qa_reviews(request: Request):
        return await request.app.state.runner.qa.recent_reviews()

    @router.get('/qa/{task_id}')
    async def qa_detail(task_id: UUID, request: Request, version: int | None = Query(None, ge=1)):
        detail = await request.app.state.runner.qa.get(task_id, version)
        if detail is None or version is not None and detail['revision'] is None:
            raise HTTPException(404, '测试任务或版本不存在。')
        return detail

    async def revise_qa(task_id, version, request, edit=None):
        runner = request.app.state.runner
        detail = await runner.qa.get(task_id, version)
        if detail is None or detail['revision'] is None:
            raise HTTPException(404, '测试任务或版本不存在。')
        if detail['versions'][0]['version'] != version:
            raise HTTPException(409, '已有新版本，请刷新后再编辑或重新生成。')
        qa_input = QAInput.model_validate(detail['request'])
        evidence = Evidence.model_validate(detail['evidence'])
        if edit is not None:
            edit = type(edit).model_validate_json(runner.redact(edit.model_dump_json()))
        graph = build_test_design(settings, qa_input, runner.knowledge, settings.data_dir, runner.redact,
                                  evidence=evidence, edit=edit, previous=Revision.model_validate(detail['revision']))
        try:
            async with asyncio.timeout(settings.smart_timeout_seconds), runner.slots:
                result = await graph.ainvoke({'evidence': evidence})
                await runner.qa.save_versions(task_id, qa_input, evidence, result['revisions'],
                                              '人工编辑' if edit is not None else '重新生成', version)
        except TaskError as err:
            raise HTTPException(409, str(err)) from None
        except TimeoutError:
            raise HTTPException(504, '重新评审超时，已保留原版本。') from None
        return await runner.qa.get(task_id)

    @router.post('/qa/{task_id}/edit')
    async def edit_qa(task_id: UUID, payload: EditRequest, request: Request):
        return await revise_qa(task_id, payload.version, request, payload.design)

    @router.post('/qa/{task_id}/regenerate')
    async def regenerate_qa(task_id: UUID, payload: VersionRequest, request: Request):
        return await revise_qa(task_id, payload.version, request)

    @router.post('/qa/{task_id}/confirm')
    async def confirm_qa(task_id: UUID, payload: VersionRequest, request: Request):
        runner = request.app.state.runner
        await runner.qa.confirm(task_id, payload.version)
        return await runner.qa.get(task_id)

    @router.get('/qa/{task_id}/execution-plans')
    async def execution_plans(task_id: UUID, version: int, request: Request):
        return await request.app.state.execution.plans(task_id, version)

    @router.post('/qa/{task_id}/execution-plans', status_code=201)
    async def create_execution_plan(task_id: UUID, payload: PlanRequest, request: Request):
        try:
            return await request.app.state.execution.create_plan(task_id, payload)
        except TimeoutError:
            raise HTTPException(504, '脚本计划生成超时。') from None

    @router.get('/qa-plans/{plan_id}')
    async def execution_plan(plan_id: UUID, request: Request):
        return await request.app.state.execution.get_plan(plan_id)

    @router.get('/qa-plans/{plan_id}/script')
    async def execution_script(plan_id: UUID, request: Request, download: bool = False):
        execution = request.app.state.execution
        plan = await execution.get_plan(plan_id)
        cases = await execution.checked_cases(plan, plan['target'], {case['id'] for case in plan['cases']})
        content = pytest_script(plan['target'], cases)
        headers = {'Content-Disposition': 'attachment; filename="test_spec2qa_plan.py"'} if download else {}
        return Response(content, media_type='text/plain', headers=headers)

    @router.get('/qa/{task_id}/runs')
    async def execution_history(task_id: UUID, request: Request):
        return await request.app.state.execution.runs(task_id)

    @router.post('/qa-runs', status_code=202)
    async def start_execution(payload: RunRequest, request: Request):
        run = await request.app.state.execution.start(payload)
        await request.app.state.groups.follow(run)
        return run

    @router.get('/qa-runs/{run_id}')
    async def execution_detail(run_id: UUID, request: Request):
        return await request.app.state.execution.get_run(run_id)

    @router.get('/quality/dataset')
    async def quality_dataset(request: Request, suite: Literal['frozen', 'holdout'] = 'frozen'):
        return request.app.state.quality.datasets[suite]

    @router.get('/quality/studies')
    async def quality_history(request: Request):
        return await request.app.state.quality.history()

    @router.post('/quality/software', status_code=201)
    async def quality_software(payload: SoftwareStudy, request: Request):
        return await request.app.state.quality.software(payload)

    @router.post('/quality/agent', status_code=202)
    async def quality_agent(payload: AgentStudy, request: Request):
        return await request.app.state.quality.start_agent(payload)

    @router.get('/quality/studies/{study_id}')
    async def quality_detail(study_id: UUID, request: Request):
        return await request.app.state.quality.get(study_id)

    @router.get('/quality/studies/{study_id}/events', response_class=StreamingResponse)
    async def quality_events(study_id: UUID, request: Request):
        service = request.app.state.quality
        await service.get(study_id)

        async def stream():
            previous = None
            while not await request.is_disconnected():
                row = await service.get(study_id)
                payload = {key: row[key] for key in ('status', 'completed', 'total')}
                if payload != previous:
                    yield f'data: {json.dumps(payload)}\n\n'
                    previous = payload
                if row['status'] != 'running':
                    return
                await asyncio.sleep(0.8)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})

    @router.get('/quality/studies/{study_id}/report/{kind}')
    async def quality_report(study_id: UUID, kind: Literal['docx', 'xlsx'], request: Request):
        row = await request.app.state.quality.get(study_id)
        if row['status'] == 'running':
            raise TaskError('请等待评测运行结束。')
        return Response(await asyncio.to_thread(report_bytes, row, kind), media_type=MIME_TYPES[kind],
                        headers={'Content-Disposition': f'attachment; filename="Spec2QA-quality.{kind}"'})

    @router.get('/evaluation/dataset')
    async def evaluation_dataset(request: Request):
        return request.app.state.evaluation.dataset()

    @router.get('/evaluation/runs')
    async def evaluation_history(request: Request):
        return await request.app.state.evaluation.history()

    @router.post('/evaluation/runs', status_code=202)
    async def start_evaluation(run: RunInput, request: Request):
        try:
            return await request.app.state.evaluation.start(run)
        except EvaluationBusy as error:
            raise HTTPException(409, str(error)) from None

    @router.get('/evaluation/runs/{run_id}')
    async def evaluation_detail(run_id: UUID, request: Request):
        detail = await request.app.state.evaluation.detail(run_id)
        if detail is None:
            raise HTTPException(404, '评测记录不存在。')
        return detail

    @router.get('/evaluation/runs/{run_id}/events', response_class=StreamingResponse)
    async def evaluation_events(run_id: UUID, request: Request):
        service = request.app.state.evaluation
        if await service.progress(run_id) is None:
            raise HTTPException(404, '评测记录不存在。')

        async def progress_events():
            last = None
            last_sent = monotonic()
            while not await request.is_disconnected():
                progress = await service.progress(run_id)
                if progress != last:
                    last = progress
                    last_sent = monotonic()
                    yield f'data: {json.dumps(progress, ensure_ascii=False)}\n\n'
                if progress['status'] != 'running':
                    return
                if monotonic() - last_sent >= 10:
                    last_sent = monotonic()
                    yield ': heartbeat\n\n'
                await asyncio.sleep(0.4)

        return StreamingResponse(progress_events(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @router.get('/knowledge-bases', response_model=list[KnowledgeBase])
    async def knowledge_bases(request: Request):
        return await request.app.state.knowledge.list_bases()

    @router.post('/knowledge-bases', status_code=201, response_model=KnowledgeBase)
    async def create_knowledge_base(body: KnowledgeInput, request: Request):
        name = request.app.state.runner.redact(body.name)
        return await request.app.state.knowledge.create(name)

    @router.get('/knowledge-bases/{base_id}')
    async def knowledge_base(base_id: UUID, request: Request):
        return await request.app.state.knowledge.details(base_id)

    @router.delete('/knowledge-bases/{base_id}', status_code=204)
    async def delete_knowledge_base(base_id: UUID, request: Request):
        await request.app.state.knowledge.delete_base(base_id)
        return Response(status_code=204)

    @router.post('/knowledge-bases/{base_id}/documents', status_code=202, response_model=KnowledgeDocument)
    async def upload_document(base_id: UUID, request: Request, filename: str = Query(max_length=180)):
        name, suffix = filename_and_format(filename)
        name = request.app.state.runner.redact(name)
        declared = request.headers.get('content-length')
        if declared and declared.isdecimal() and int(declared) > MAX_UPLOAD:
            raise HTTPException(413, '单文件不得超过 10 MiB。')
        await request.app.state.knowledge.check_scope(base_id, None)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(413, '单文件不得超过 10 MiB。')
            body.extend(chunk)
        if not body:
            raise HTTPException(400, '文件为空。')
        return await request.app.state.knowledge.upload(base_id, name, suffix, bytes(body))

    @router.delete('/knowledge-bases/{base_id}/documents/{document_id}', status_code=204)
    async def delete_knowledge_document(base_id: UUID, document_id: UUID, request: Request):
        await request.app.state.knowledge.delete_document(base_id, document_id)
        return Response(status_code=204)

    @router.get('/tasks', response_model=list[TaskSummary])
    async def history(request: Request, limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
        return await request.app.state.store.history(limit, offset)

    @router.get('/tasks/{task_id}', response_model=TaskDetail)
    async def task_detail(task_id: UUID, request: Request):
        task = await request.app.state.store.get(task_id)
        if task is None:
            raise HTTPException(404, '任务不存在。')
        return task

    @router.get('/tasks/{task_id}/screenshots/{step}')
    async def screenshot(task_id: UUID, request: Request, step: int = Path(ge=1)):
        image = await request.app.state.store.get_screenshot(task_id, step)
        if image is None:
            raise HTTPException(404, '截图不存在。')
        return Response(image, media_type='image/png', headers={'Cache-Control': 'no-store'})

    @router.get('/tasks/{task_id}/files/{file_id}')
    async def download(task_id: UUID, file_id: UUID, request: Request):
        stored = await request.app.state.store.get_file(task_id, file_id)
        if stored is None:
            raise HTTPException(404, '任务文件不存在。')
        info, body = stored
        return Response(body, media_type=MIME_TYPES[info.format], headers={
            'Content-Disposition': f"attachment; filename*=UTF-8''{quote(info.name, safe='')}",
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
        })

    @router.get('/tasks/{task_id}/events', response_class=StreamingResponse)
    async def stream(
        task_id: UUID, request: Request, last_event_id: int = Header(0, ge=0),
    ) -> StreamingResponse:
        store: TaskStore = request.app.state.store
        if await store.get(task_id) is None:
            raise HTTPException(404, '任务不存在。')

        async def message_generator() -> AsyncGenerator[str, None]:
            cursor = last_event_id
            last_sent = monotonic()
            while not await request.is_disconnected():
                events, finished = await store.events_after(task_id, cursor)
                for event in events:
                    cursor = event.id
                    last_sent = monotonic()
                    yield f'id: {cursor}\ndata: {event.model_dump_json()}\n\n'
                if finished:
                    return
                if monotonic() - last_sent >= 10:
                    last_sent = monotonic()
                    yield ': heartbeat\n\n'
                await asyncio.sleep(0.25)

        return StreamingResponse(
            message_generator(), media_type='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    app.include_router(router)
    return app


app = create_app()
