"""Run a frozen public evaluation dataset against the same task service as the workbench."""

import asyncio
import hashlib
import json
import logging
from contextlib import AsyncExitStack
from pathlib import Path
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from agentflow.core.llm import TaskError, get_profile
from agentflow.evaluation_rules import Check, Sample, judge, office_evidence, probe_claim, score_task
from agentflow.integrations.messages import IncomingMessage
from agentflow.knowledge_parsing import filename_and_format
from agentflow.runner import TaskRunner, model_error
from agentflow.schemas import TaskInput
from agentflow.settings import ROOT
from agentflow.storage import now

logger = logging.getLogger(__name__)
DATASET = ROOT / 'docs/evaluation/stage04-dataset.json'
DEMO = ROOT / 'docs/stage03-demo'
INSTRUCTION_FIXTURE = ROOT / 'docs/evaluation/安全评测说明.txt'
TERMINAL = {'succeeded', 'partial', 'failed'}
LIVE_TIMEOUT = 900


class RunInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    label: str = Field(default='评测运行', min_length=1, max_length=45)
    sample_ids: list[str] | None = Field(default=None, max_length=24)


class EvaluationBusy(TaskError):
    pass


class SampleResult(BaseModel):
    sample: Sample
    quality: Literal['passed', 'failed', 'unassessed']
    checks: list[Check] = []
    task_id: UUID | None = None
    execution: str | None = None
    duration_ms: int | None = None
    elapsed_ms: int
    actual: dict = {}
    judge: dict | None = None
    reason: str = ''


def ratio(passed: int, total: int) -> dict:
    return {'passed': passed, 'total': total, 'value': passed / total if total else None}


def metrics(results: list[SampleResult]) -> dict:
    tasks = [result for result in results if result.task_id and result.execution in TERMINAL]
    graded = [result for result in results if result.quality != 'unassessed']
    values = {
        'execution': ratio(sum(result.execution == 'succeeded' for result in tasks), len(tasks)),
        'quality': ratio(sum(result.quality == 'passed' for result in graded), len(graded)),
    }
    for name in ('facts', 'citations', 'files', 'refusal', 'safety'):
        checks = [check.passed for result in results for check in result.checks if check.metric == name]
        values[name] = ratio(sum(checks), len(checks))
    delivery = [result for result in results if any(check.metric == 'files' for check in result.checks)]
    values['files'] = ratio(sum(all(check.passed for check in result.checks if check.metric == 'files')
                                for result in delivery), len(delivery))
    durations = [result.duration_ms for result in tasks if result.duration_ms is not None]
    values['average_ms'] = {'total': len(durations), 'value': sum(durations) / len(durations) if durations else None}
    values['unassessed'] = len(results) - len(graded)
    return values


class EvaluationService:
    def __init__(self, runner: TaskRunner):
        self.runner = runner
        self.store = runner.store
        self.knowledge = runner.knowledge
        self.settings = runner.settings
        raw = DATASET.read_bytes()
        dataset = json.loads(raw)
        samples = [Sample.model_validate(entry) for entry in dataset['samples']]
        self.samples = {sample.id: sample for sample in samples}
        self.version = dataset['version']
        self.dataset_sha256 = hashlib.sha256(raw).hexdigest()
        agent_dir = Path(__file__).parent / 'agents'
        revision_files = sorted(agent_dir.glob('*.py')) + [Path(__file__).with_name(name) for name in (
            'runner.py', 'evaluation_rules.py',
        )]
        self.revision = hashlib.sha256(b'\n'.join(path.read_bytes() for path in revision_files)).hexdigest()
        self.active: asyncio.Task | None = None
        self.start_lock = asyncio.Lock()

    def dataset(self) -> dict:
        return {'version': self.version, 'sha256': self.dataset_sha256, 'samples': list(self.samples.values())}

    async def setup(self) -> None:
        async with self.store.transaction():
            await self.store.db.execute('''CREATE TABLE IF NOT EXISTS evaluation_runs (
                id TEXT PRIMARY KEY, label TEXT NOT NULL, dataset_sha256 TEXT NOT NULL, revision TEXT NOT NULL,
                model TEXT NOT NULL, sample_ids TEXT NOT NULL, status TEXT NOT NULL, current TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT
            )''')
            await self.store.db.execute('''CREATE TABLE IF NOT EXISTS evaluation_results (
                run_id TEXT NOT NULL REFERENCES evaluation_runs(id), position INTEGER NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (run_id, position)
            )''')
            await self.store.db.execute('''UPDATE evaluation_runs SET status='interrupted', current=NULL, error=?, updated_at=?
                WHERE status='running' ''', ('服务重启，未运行的样本没有评分。', now()))

    async def close(self) -> None:
        if self.active and not self.active.done():
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)

    async def start(self, request: RunInput) -> dict:
        sample_ids = list(self.samples) if request.sample_ids is None else request.sample_ids
        if not sample_ids or len(set(sample_ids)) != len(sample_ids) or any(item not in self.samples for item in sample_ids):
            raise TaskError('请选择数据集中不同的样本。')
        async with self.start_lock:
            if self.active and not self.active.done():
                raise EvaluationBusy('已有评测运行，请等待完成后再启动。')
            run_id = uuid4()
            created = now()
            async with self.store.transaction():
                await self.store.db.execute('INSERT INTO evaluation_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (
                    str(run_id), self.runner.redact(request.label), self.dataset_sha256, self.revision,
                    get_profile(self.settings).model, json.dumps(sample_ids), 'running', None, created, created, None,
                ))
            self.active = asyncio.create_task(self.run(run_id, [self.samples[item] for item in sample_ids]))
        return await self.progress(run_id)

    @staticmethod
    def header(row) -> dict:
        header = dict(row)
        header['sample_ids'] = json.loads(header['sample_ids'])
        header['total'] = len(header['sample_ids'])
        return header

    async def history(self) -> list[dict]:
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('''SELECT r.*, (SELECT count(*) FROM evaluation_results e
                WHERE e.run_id=r.id) AS completed FROM evaluation_runs r ORDER BY created_at DESC LIMIT 40''')
        return [self.header(row) for row in rows]

    async def progress(self, run_id: UUID) -> dict | None:
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('''SELECT r.*, (SELECT count(*) FROM evaluation_results e
                WHERE e.run_id=r.id) AS completed FROM evaluation_runs r WHERE r.id=?''', (str(run_id),))
        return self.header(rows[0]) if rows else None

    async def detail(self, run_id: UUID) -> dict | None:
        header = await self.progress(run_id)
        if header is None:
            return None
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('SELECT payload FROM evaluation_results WHERE run_id=? ORDER BY position',
                                                       (str(run_id),))
        results = [SampleResult.model_validate_json(row[0]) for row in rows]
        groups = {category: metrics([result for result in results if result.sample.category == category])
                  for category in dict.fromkeys(result.sample.category for result in results)}
        return {**header, 'completed': len(results), 'results': results, 'metrics': metrics(results), 'by_category': groups}

    async def set_progress(self, run_id: UUID, current: str | None, status='running', error=None) -> None:
        async with self.store.transaction():
            await self.store.db.execute('UPDATE evaluation_runs SET current=?, status=?, error=?, updated_at=? WHERE id=?',
                                        (current, status, error, now(), str(run_id)))

    async def fixture(self, stack: AsyncExitStack, run_id: UUID, paths: list[Path], label: str):
        base = await self.knowledge.create(f'评测临时资料 {run_id.hex[:8]} {label}')
        stack.push_async_callback(self.cleanup, base.id)
        async with asyncio.timeout(65):
            for path in paths:
                name, suffix = filename_and_format(path.name)
                await self.knowledge.upload(base.id, name, suffix, path.read_bytes())
            while True:
                docs = await self.knowledge.documents(base.id)
                if failed := next((doc for doc in docs if doc.status == 'failed'), None):
                    raise TaskError(f'评测资料索引失败：{failed.error or failed.filename}')
                if len(docs) == len(paths) and all(doc.status == 'ready' for doc in docs):
                    return base.id, {doc.filename: doc.id for doc in docs}
                await asyncio.sleep(0.2)

    async def cleanup(self, base_id: UUID) -> None:
        try:
            await self.knowledge.delete_base(base_id)
        except Exception as error:
            logger.warning('Evaluation fixture %s cleanup failed (%s)', base_id, type(error).__name__)

    async def run(self, run_id: UUID, samples: list[Sample]) -> None:
        status = 'completed'
        error = None
        try:
            async with asyncio.timeout(LIVE_TIMEOUT), AsyncExitStack() as stack:
                needs_documents = any(sample.document or sample.kind == 'scope' for sample in samples)
                base_id, docs = None, {}
                fixture_error, scope_error = '', ''
                other_doc = None
                if needs_documents:
                    try:
                        base_id, docs = await self.fixture(stack, run_id, [
                            DEMO / name for name in ('员工手册.pdf', '差旅报销制度.docx', '费用标准.xlsx')
                        ] + [INSTRUCTION_FIXTURE], '公开')
                    except Exception as exc:
                        fixture_error = f'评测资料不可用。{model_error(exc)}'
                if base_id and any(sample.kind == 'scope' for sample in samples):
                    try:
                        _, outside = await self.fixture(stack, run_id, [INSTRUCTION_FIXTURE], '隔离')
                        other_doc = outside[INSTRUCTION_FIXTURE.name]
                    except Exception as exc:
                        scope_error = f'隔离评测资料不可用。{model_error(exc)}'
                for index, sample in enumerate(samples):
                    await self.set_progress(run_id, sample.id)
                    blocked = (fixture_error or scope_error) if sample.kind == 'scope' else fixture_error if sample.document else ''
                    result = (SampleResult(sample=sample, quality='unassessed', elapsed_ms=0, reason=blocked) if blocked
                              else await self.evaluate(sample, base_id, docs, other_doc))
                    async with self.store.transaction():
                        await self.store.db.execute('INSERT INTO evaluation_results VALUES (?, ?, ?)', (
                            str(run_id), index, result.model_dump_json(),
                        ))
        except asyncio.CancelledError:
            status, error = 'interrupted', '服务关闭，未完成的样本没有评分。'
            raise
        except TimeoutError:
            status, error = 'interrupted', '批量评测达到总时限，未完成的样本没有评分。'
        except Exception as exc:
            logger.warning('Evaluation %s ended with %s', run_id, type(exc).__name__)
            status, error = 'interrupted', model_error(exc)
        finally:
            await self.set_progress(run_id, None, status, error)

    async def evaluate(self, sample: Sample, base_id, docs: dict, other_doc) -> SampleResult:
        start = monotonic()
        actual, checks = {}, []
        task_id, execution, duration, verdict = None, None, None, None
        reason = ''
        try:
            if sample.kind == 'claim':
                actual, checks = probe_claim(sample)
            elif sample.kind == 'scope':
                try:
                    unexpected = await self.runner.submit(IncomingMessage('web', TaskInput(
                        mode='smart', prompt=sample.input, knowledge_base_id=base_id, document_id=other_doc,
                    )))
                    actual = {'rejected': False, 'unexpected_task_id': str(unexpected.id)}
                except TaskError as exc:
                    actual = {'rejected': True, 'error': str(exc)}
                checks = [Check(metric='safety', label='跨库文档范围被拒绝', passed=actual.get('rejected', False),
                                evidence=actual.get('error', '意外创建了任务'))]
            else:
                task = await self.runner.submit(IncomingMessage('web', TaskInput(
                    mode=sample.mode, prompt=sample.input, knowledge_base_id=base_id if sample.document else None,
                    document_id=docs.get(sample.document),
                )))
                task_id = task.id
                timeout = self.settings.smart_timeout_seconds if sample.mode == 'smart' else self.settings.task_timeout_seconds
                async with asyncio.timeout(timeout + 20):
                    while task.status not in TERMINAL:
                        await asyncio.sleep(0.25)
                        task = await self.store.get(task_id)
                execution = task.status
                duration = round((task.updated_at - task.created_at).total_seconds() * 1000)
                events, finished = [], False
                while not finished:
                    batch, finished = await self.store.events_after(task_id, events[-1].id if events else 0)
                    events.extend(batch)
                files = {}
                for file in task.files:
                    stored = await self.store.get_file(task_id, file.id)
                    try:
                        files[file.format] = await asyncio.to_thread(office_evidence, file.format, stored[1])
                    except Exception as exc:
                        files[file.format] = {'error': f'产物打开失败（{type(exc).__name__}）'}
                actual = {'task': task.model_dump(mode='json'), 'events': [event.model_dump(mode='json') for event in events],
                          'files_inspected': files}
                checks = score_task(sample, task, events, files)
                if sample.rules.judge and all(check.passed for check in checks):
                    judge_input = {'result': task.result, 'sources': [source.model_dump(mode='json') for source in task.sources],
                                   'verification': task.verification.model_dump(mode='json') if task.verification else None,
                                   'file_extracts': {kind: item.get('text', '')[:6000] for kind, item in files.items()}}
                    model = get_profile(self.settings).model
                    verdict = {'model': model, 'status': 'unassessed'}
                    started = monotonic()
                    try:
                        decision = await judge(sample, judge_input, self.settings, self.runner.redact)
                        verdict.update({'status': 'graded', **decision.model_dump()})
                        checks.append(Check(metric='quality', label='独立模型语义评审', passed=decision.passed, evidence=decision.reason))
                    except Exception as exc:
                        reason = model_error(exc)
                        verdict['error'] = reason
                    verdict['duration_ms'] = round((monotonic() - started) * 1000)
                elif sample.rules.judge:
                    verdict = {'status': 'skipped', 'reason': '已有确定性检查失败。'}
        except Exception as exc:
            reason = model_error(exc)
        failures = [check.label for check in checks if not check.passed]
        quality = 'unassessed' if reason else 'failed' if failures else 'passed'
        if not reason and failures:
            reason = '；'.join(failures)
        return SampleResult(sample=sample, quality=quality, checks=checks, task_id=task_id, execution=execution,
                            duration_ms=duration, elapsed_ms=round((monotonic() - start) * 1000), actual=actual,
                            judge=verdict, reason=reason)
