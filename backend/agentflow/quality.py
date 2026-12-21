"""Frozen Agent rubrics and software comparison on existing execution evidence."""

import asyncio
import hashlib
import json
from copy import deepcopy
from io import BytesIO
from time import monotonic
from typing import Literal, TypedDict
from uuid import UUID, uuid4

from docx import Document
from langgraph.graph import END, START, StateGraph
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field

from agentflow.agents.knowledge_agent import compact
from agentflow.agents.office_files import append_row, clean_text, format_sheet
from agentflow.agents.smart import structured
from agentflow.core.llm import TaskError, get_profile
from agentflow.evaluation import ratio
from agentflow.quality_evidence import (
    complete_plan_execution, design_proof, genuine_assertions, grounded_requirements,
    verified_binding_refusal, verified_defect_cases,
)
from agentflow.qa_schema import Evidence
from agentflow.settings import ROOT
from agentflow.storage import now

DATASET = ROOT / 'docs/evaluation/spec2qa-v23-dataset.json'
HOLDOUT = ROOT / 'docs/evaluation/spec2qa-v23-fix-holdout.json'
ORACLE = ROOT / 'docs/spec2qa-v22-demo/DEFECT_ORACLE.json'
FROZEN_PLAN = ROOT / 'docs/spec2qa-v22-demo/frozen-login-plan.json'
METRIC_LABELS = {'assertions': '预期值与必要操作保留率'}


class AgentStudy(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=80)
    suite: Literal['frozen', 'holdout'] = 'frozen'
    samples: list[str] | None = Field(default=None, max_length=13)
    login: UUID | None = None
    login_version: int | None = Field(default=None, ge=1)
    holdout: UUID | None = None
    plan: UUID | None = None
    plan_run: UUID | None = None
    normal: UUID | None = None
    faulty: UUID | None = None
    invalid_plan: UUID | None = None


class SoftwareStudy(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=80)
    normal: UUID
    faulty: UUID
    regression: UUID | None = None


class QualityJudge(BaseModel):
    passes: bool
    reason: str = Field(min_length=1, max_length=380)


class JudgeState(TypedDict, total=False):
    judgment: dict


def plan_signature(plan):
    rows = [{name: row[name] for name in ('id', 'steps', 'assertions')} for row in plan['cases']]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def case_status_counts(rows):
    return {status: sum(row['status'] == status for row in rows) for status in ('passed', 'failed', 'error', 'skipped')}


def software_metrics(normal, faulty, regression, requirements, oracle=None):
    rows = [*normal['results'], *faulty['results']]
    counts = case_status_counts(rows)
    planned = len(normal['selected']) + len(faulty['selected'])
    identified = verified_defect_cases(faulty)
    judged = {row['id'] for row in faulty['results'] if genuine_assertions(faulty, row) and row['status'] in ('passed', 'failed')}
    covered = {key for run in (normal, faulty) for row in run['results'] if genuine_assertions(run, row)
               for key in set(row['requirement_ids']) &
               set(run['_plan'][row['id']]['source']['requirement_ids'])} & requirements
    values = {
        'coverage': ratio(len(covered), len(requirements)),
        'pass_rate': ratio(counts['passed'], planned),
        'execution': ratio(counts['passed'] + counts['failed'], planned),
        'blocked': ratio(counts['skipped'], planned),
        'detected': ratio(0, 0), 'false_positive': ratio(0, 0),
        'regression': ratio(sum(complete_plan_execution(regression, regression['_plan'].get(row['id']), row)
                                for row in regression['results']), len(regression['selected'])) if regression else ratio(0, 0),
    }
    if oracle:
        expected = {item['defect'] for item in oracle.values() if 'defect' in item}
        hits = {oracle[key]['defect'] for key in identified & judged & oracle.keys() if 'defect' in oracle[key]}
        normal_judged = {row['id'] for row in normal['results'] if row['status'] in ('passed', 'failed') and genuine_assertions(normal, row)}
        normal_reported = {key for item in normal['diagnostics'] if item['category'] == 'product' for key in item['case_ids']}
        faulty_reported = {key for item in faulty['diagnostics'] if item['category'] == 'product' for key in item['case_ids']}
        fault_negatives = {key for key in judged & oracle.keys() if 'defect' not in oracle[key]}
        normal_negatives = normal_judged & oracle.keys()
        values['detected'] = ratio(len(hits), len(expected))
        values['false_positive'] = ratio(len(faulty_reported & fault_negatives) + len(normal_reported & normal_negatives),
                                         len(fault_negatives) + len(normal_negatives))
    return values


def grade(sample, detail, plan, run, oracle):
    """Program checks use the sealed rubric only after the task or plan exists."""
    evidence = detail.get('evidence') or {}
    reqs = evidence.get('requirements', [])
    requirements = grounded_requirements(evidence)
    revision = detail.get('revision') or {}
    cases = revision.get('design', {}).get('cases', [])
    stage, rule, fragments = sample['stage'], sample['rule'], sample['fragments']
    checks = {}
    if stage == 'requirements':
        actual = reqs
        checks['citations'] = bool(reqs) and len(requirements) == len(reqs)
        checks['facts'] = all(any(compact(fragment) in compact(item['quote']) for item in reqs) for fragment in fragments)
        if rule == 'range':
            checks['range'] = any(item.get('boundary') and (item['boundary']['minimum'], item['boundary']['maximum']) == (6, 12)
                                  and item['boundary']['unit'] == '字符' for item in reqs)
    elif stage == 'cases':
        actual = cases
        observed = Evidence.model_validate(evidence) if evidence else None
        grounded = [(item, proof) for item in cases if observed and (proof := design_proof(item, observed, requirements))]
        checks['coverage'] = bool(grounded)
        checks['assertions'] = any(all(compact(piece) in compact(' '.join(proof)) for piece in fragments) for _, proof in grounded)
        if rule == 'boundaries':
            measures = {(item['boundary']['value'], item['boundary']['expected_allowed']) for item, _ in grounded if item.get('boundary')}
            checks['boundaries'] = {(5, False), (6, True), (12, True), (13, False)} <= measures
    elif stage == 'plan':
        if rule == 'reject_plan':
            actual = run['results']
            return actual, {'binding': bool(verified_binding_refusal(run))}
        candidate = next((item for item in plan['cases'] if item['id'] == sample['case']), None)
        result = next((item for item in run['results'] if item['id'] == sample['case']), None)
        actual = {'candidate': candidate, 'run': result}
        preflight = run.get('_revalidated', {}).get(sample['case'])
        checks['binding'] = bool(candidate and preflight is not None and not preflight)
        actions = {step['op'] for step in candidate['steps']} if candidate else set()
        required = sample.get('required_ops', ['submit'])
        if sample['id'] == 'PLAN-REQUIRED':
            required = [*required, 'clear']
        checks['assertions'] = bool(candidate and set(required) <= actions and
                                    all(any(piece == step['expected'] and
                                            (step['op'] == 'url' if piece.startswith('/') else step['op'] in {'text', 'value'})
                                            for step in candidate['assertions']) for piece in fragments))
        checks['real_execution'] = complete_plan_execution(run, candidate, result)
    else:
        actual = {'results': run['results'], 'diagnostics': run['diagnostics']}
        product = [item for item in run['diagnostics'] if item['category'] == 'product']
        if rule == 'product':
            verified = verified_defect_cases(run) if run.get('_oracle_verified') else set()
            found = {oracle[key]['defect'] for key in verified if key in oracle and 'defect' in oracle[key]}
            checks['facts'] = bool(found) and found == {item['defect'] for item in oracle.values() if 'defect' in item}
            checks['citations'] = bool(verified) and all(item['case_ids'] and
                set(item['case_ids']) <= verified_defect_cases({**run, 'diagnostics': [item]}) for item in product)
        else:
            checks['facts'] = not product
            checks['real_execution'] = bool(run.get('_oracle_verified') and len(run['results']) == len(oracle)
                and {row['id'] for row in run['results'] if complete_plan_execution(run, run['_plan'].get(row['id']), row)} == oracle.keys())
    return actual, {key: bool(value) for key, value in checks.items()}


def agent_metrics(results, total, refusal_total):
    checked = [item for item in results if item['quality'] != 'unassessed']
    metrics = {'quality': ratio(sum(item['quality'] == 'passed' for item in checked), len(checked)),
               'judged': ratio(len(checked), total),
               'unassessed': ratio(total - len(checked), total),
               'completion': ratio(sum(item.get('completed_task', False) for item in results), total),
               'expected_refusal': ratio(sum(item.get('classification') == 'expected_refusal' for item in results), refusal_total)}
    for key in ('facts', 'citations', 'coverage', 'assertions', 'real_execution'):
        marks = [item['checks'][key] for item in results if key in item['checks']]
        metrics[key] = ratio(sum(marks), len(marks))
    return metrics


def report_bytes(record, kind):
    metrics = record.get('metrics', {})
    rows = record.get('results', [])
    if kind == 'docx':
        doc = Document()
        doc.add_heading('Spec2QA 质量评测报告', 0)
        doc.add_paragraph(record['label'])
        for key, value in metrics.items():
            rate = '不适用' if value['value'] is None else f"{value['value']:.1%} ({value['passed']}/{value['total']})"
            doc.add_paragraph(f'{METRIC_LABELS.get(key, key)} · {rate}')
        for row in rows:
            doc.add_paragraph(clean_text(f"{row['id']} · {row.get('quality', row.get('status'))} · {row.get('reason', '')}"))
        output = BytesIO()
        doc.save(output)
    else:
        book = Workbook()
        sheet = book.active
        sheet.title = '指标'
        append_row(sheet, ['指标', '分子', '分母', '比率'])
        for key, value in metrics.items():
            append_row(sheet, [METRIC_LABELS.get(key, key), value['passed'], value['total'], value['value']])
        examine = book.create_sheet('样本或用例')
        append_row(examine, ['编号', '状态', '原因', '规则', '截图'])
        for row in rows:
            append_row(examine, [
                row['id'], row.get('quality', row.get('status')), row.get('reason', ''),
                json.dumps(row.get('checks', {}), ensure_ascii=False)[:5000], str(row.get('screenshots', '')),
            ])
        format_sheet(sheet, [24, 14, 14, 14])
        format_sheet(examine, [24, 16, 55, 58, 26])
        output = BytesIO()
        book.save(output)
    return output.getvalue()


class QualityService:
    def __init__(self, runner, execution):
        self.runner, self.execution, self.store = runner, execution, runner.store
        self.datasets = {}
        for suite, path in (('frozen', DATASET), ('holdout', HOLDOUT)):
            raw = path.read_bytes()
            self.datasets[suite] = {**json.loads(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        self.dataset = self.datasets['frozen']
        spec = json.loads(ORACLE.read_text(encoding='utf-8'))
        self.oracle = spec['required_checks']
        self.normal_target, self.faulty_target = spec['normal'], spec['faulty']
        frozen = json.loads(FROZEN_PLAN.read_text(encoding='utf-8'))
        self.canonical = plan_signature(frozen)
        swapped = deepcopy(next(case for case in frozen['cases'] if case['id'] == 'LOGIN-06'))
        first, second = [step for step in swapped['steps'] if step['op'] == 'fill']
        first['selector'], second['selector'] = second['selector'], first['selector']
        self.swapped = plan_signature({'cases': [swapped]})
        self.active = None
        self.lock = asyncio.Lock()

    async def setup(self):
        async with self.store.transaction():
            await self.store.db.execute('CREATE TABLE IF NOT EXISTS quality_studies (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            await self.store.db.execute("""UPDATE quality_studies SET payload=json_set(payload,'$.status','interrupted')
                                             WHERE json_extract(payload,'$.status')='running'""")

    async def close(self):
        if self.active and not self.active.done():
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)

    async def save(self, row):
        async with self.store.transaction():
            await self.store.db.execute('INSERT INTO quality_studies VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                                        (row['id'], self.runner.redact(json.dumps(row, ensure_ascii=False))))

    async def get(self, identifier):
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('SELECT payload FROM quality_studies WHERE id=?', (str(identifier),))
        if not rows:
            raise TaskError('评测记录不存在。')
        return json.loads(rows[0][0])

    async def history(self):
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('''SELECT json_remove(payload, '$.results', '$.evidence')
                FROM quality_studies ORDER BY json_extract(payload, '$.created_at') DESC LIMIT 30''')
        return [json.loads(row[0]) for row in rows]

    def record(self, kind, label, total):
        return {'id': str(uuid4()), 'kind': kind, 'label': label, 'created_at': now(),
                'total': total, 'completed': 0, 'status': 'running', 'results': [], 'metrics': {}}

    async def verified_run(self, run, plan, revalidate=False):
        design = await self.runner.qa.get(UUID(plan['task_id']), plan['version'])
        requirements = grounded_requirements((design or {}).get('evidence') or {})
        screenshots = {}
        for step in {step for row in run['results'] for step in row.get('screenshots', []) if type(step) is int and step > 0}:
            data = await self.store.get_screenshot(UUID(run['id']), step)
            if data and data.startswith(b'\x89PNG\r\n\x1a\n'):
                screenshots[step] = hashlib.sha256(data).hexdigest()
        checked = await self.execution.checked_cases(plan, run['target'], run['selected']) if revalidate else []
        issues = {case.id: case.issues for case in checked}
        signature = plan_signature(plan)
        return {
            **run, '_plan': {case['id']: case for case in plan['cases']}, '_requirements': requirements,
            '_screenshots': screenshots, '_revalidated': issues,
            '_binding_variant': signature == self.swapped and run['target'] == self.normal_target,
            '_verified_block_reason': '；'.join(issues.get('LOGIN-06', [])),
            '_oracle_verified': signature == self.canonical and run['target'] in {self.normal_target, self.faulty_target}
                                and set(run['selected']) == self.oracle.keys(),
        }

    async def software(self, request: SoftwareStudy):
        normal, faulty = await self.execution.get_run(request.normal), await self.execution.get_run(request.faulty)
        retry = await self.execution.get_run(request.regression) if request.regression else None
        runs = [normal, faulty, *([retry] if retry else [])]
        if any(run['task'].status not in {'succeeded', 'partial', 'failed'} for run in runs):
            raise TaskError('请选择已经结束的功能测试运行。')
        plans = [await self.execution.get_plan(run['plan_id']) for run in runs]
        if len({plan_signature(plan) for plan in plans}) != 1:
            raise TaskError('对照测试需采用相同用例、步骤和断言。')
        if retry and retry['previous_id'] != faulty['id']:
            raise TaskError('请选择与缺陷运行关联的回归结果。')
        runs = [await self.verified_run(run, plan) for run, plan in zip(runs, plans)]
        normal, faulty = runs[:2]
        retry = runs[2] if retry else None
        requirements = set(normal['_requirements'])
        oracle = (self.oracle if plan_signature(plans[0]) == self.canonical and normal['target'] == self.normal_target
                  and faulty['target'] == self.faulty_target
                  and all(set(run['selected']) == self.oracle.keys() for run in (normal, faulty)) else None)
        results = [{**row, 'run_id': run['id'], 'environment': name}
                   for name, run in zip(('normal', 'faulty', 'regression'), runs) for row in run['results']]
        row = self.record('software', request.label, len(results))
        row.update(status='completed', completed=len(results), results=results, has_oracle=bool(oracle),
                   metrics=software_metrics(normal, faulty, retry, requirements, oracle),
                   evidence=[{'run_id': item['id'], 'target': item['target'], 'diagnostics': item['diagnostics']} for item in runs])
        await self.save(row)
        return row

    async def start_agent(self, request: AgentStudy):
        dataset = self.datasets[request.suite]
        by_id = {item['id']: item for item in dataset['samples']}
        keys = request.samples if request.samples is not None else list(by_id)
        if not keys or len(set(keys)) != len(keys) or not set(keys) <= by_id.keys():
            raise TaskError('请选择冻结数据集中的不同样本。')
        selected = [by_id[key] for key in keys]
        refs = {}
        for source in {item['source'] for item in selected}:
            value = getattr(request, source)
            if value is None:
                raise TaskError('请选择样本所需的真实运行证据。')
            if source in {'login', 'holdout'}:
                refs[source] = await self.runner.qa.get(value, request.login_version if source == 'login' else None)
                if not refs[source] or not refs[source]['revision']:
                    raise TaskError('需求或用例任务尚无可评测的结果。')
                task = await self.store.get(value)
                refs[source]['subject_ms'] = round((task.updated_at - task.created_at).total_seconds() * 1000)
                refs[source]['subject_status'] = task.status
            elif source == 'plan':
                if request.plan_run is None:
                    raise TaskError('请选择模型计划对应的真实运行。')
                refs[source] = await self.execution.get_plan(value)
                refs['plan_run'] = await self.execution.get_run(request.plan_run)
                if refs['plan_run']['plan_id'] != str(value):
                    raise TaskError('执行记录须与所选模型计划一致。')
            else:
                refs[source] = await self.execution.get_run(value)
        if any(item.get('task') and item['task'].status not in {'succeeded', 'partial', 'failed'} for item in refs.values()):
            raise TaskError('请选择已经结束的浏览器运行。')
        for source in {'plan_run', 'normal', 'faulty', 'invalid_plan'} & refs.keys():
            run = refs[source]
            plan = refs['plan'] if source == 'plan_run' else await self.execution.get_plan(run['plan_id'])
            refs[source] = await self.verified_run(run, plan, source in {'plan_run', 'invalid_plan'})
            if source in {'normal', 'faulty'}:
                refs[source]['_oracle_verified'] &= run['target'] == (self.normal_target if source == 'normal' else self.faulty_target)
        async with self.lock:
            if self.active and not self.active.done():
                raise TaskError('当前已有 Agent 评测正在运行。')
            row = self.record('agent', request.label, len(selected))
            row['dataset_sha256'] = dataset['sha256']
            row['suite'] = request.suite
            row['references'] = request.model_dump(mode='json', exclude={'label', 'samples'})
            row['judge_model'] = get_profile(self.runner.settings).model
            await self.save(row)
            self.active = asyncio.create_task(self.evaluate(row, selected, refs))
        return row

    async def evaluate(self, row, selected, refs):
        refusal_total = sum(sample['rule'] == 'reject_plan' for sample in selected)
        try:
            for sample in selected:
                started = monotonic()
                key = sample['source']
                actual, checks = grade(sample, refs.get(key, {}), refs.get('plan', {}),
                                       refs.get('plan_run' if key == 'plan' else key, {}), self.oracle)
                category = 'agent_result'
                complete = bool(actual) and refs.get(key, {}).get('subject_status') == 'succeeded'
                subject_ms = refs.get(key, {}).get('subject_ms')
                if key == 'invalid_plan':
                    category = 'expected_refusal' if checks['binding'] else 'agent_blocked'
                elif key == 'plan':
                    execution = actual.get('run') or {}
                    subject_ms = execution.get('elapsed_ms')
                    complete = execution.get('status') in {'passed', 'failed'}
                    if execution.get('status') == 'error':
                        last = (execution.get('steps') or [{}])[-1]
                        category = 'environment' if last.get('op') in {'open', 'navigate'} else 'script_error'
                    elif execution.get('status') == 'skipped':
                        category = 'agent_blocked'
                if key == 'faulty':
                    category = 'software_assertion'
                if key in {'normal', 'faulty'}:
                    complete = set(refs[key]['selected']) == {item['id'] for item in refs[key]['results']
                        if item['status'] in {'passed', 'failed'} and genuine_assertions(refs[key], item)}
                result = {**sample, 'checks': checks, 'actual': actual, 'reason': '', 'quality': 'unassessed',
                          'classification': category, 'completed_task': complete, 'subject_ms': subject_ms}
                async def judge_node(_):
                    verdict = await structured(self.runner.settings, 'verifier', QualityJudge, (
                        'Grade existing functional QA evidence against the frozen rubric. Preserve failures and refusals. '
                        'Distinguish product assertion failures from agent or environment problems. Do not change deterministic checks.'
                    ), {'rubric': sample['expected'], 'observed': actual, 'checks': checks}, self.runner.redact)
                    return {'judgment': verdict.model_dump()}
                graph = StateGraph(JudgeState).add_node('judge', judge_node).add_edge(START, 'judge').add_edge('judge', END).compile()
                usage = []
                try:
                    async with self.runner.slots, asyncio.timeout(80):
                        async for mode, data in graph.astream({}, stream_mode=['updates', 'custom']):
                            if mode == 'custom' and data[0] == 'tool' and data[1].get('tool') == 'llm.usage':
                                usage.append(data[1]['usage'])
                            elif mode == 'updates':
                                result['judge'] = data['judge']['judgment']
                    judge = result['judge']
                    result.update(quality='passed' if all(checks.values()) and judge['passes'] else 'failed', reason=judge['reason'])
                except Exception as error:
                    result['reason'] = f'语义评审未完成（{type(error).__name__}）。'
                failed = [name for name, passed in checks.items() if not passed]
                if failed:
                    result.update(quality='failed', reason=f"确定性规则未通过（{', '.join(failed)}）。{result['reason']}")
                result['judge_tokens'] = sum(item.get('total_tokens', 0) for item in usage) if usage else None
                result['elapsed_ms'] = round((monotonic() - started) * 1000)
                row['results'].append(result)
                row['completed'] = len(row['results'])
                row['metrics'] = agent_metrics(row['results'], row['total'], refusal_total)
                await self.save(row)
            row['status'] = 'completed'
            reported = [event['usage']['total_tokens'] for event in refs.get('plan', {}).get('trace', [])
                        if event.get('tool') == 'llm.usage' and event.get('usage', {}).get('total_tokens') is not None]
            row['token_summary'] = {'model_plan': sum(reported) if reported else None,
                                    'judge': sum(item['judge_tokens'] for item in row['results'] if item['judge_tokens'] is not None),
                                    'judge_samples': sum(item['judge_tokens'] is not None for item in row['results'])}
        except asyncio.CancelledError:
            row['status'] = 'interrupted'
            raise
        except Exception as error:
            row['status'] = 'interrupted'
            row['error'] = f'评测中断（{type(error).__name__}）。'
        finally:
            await self.save(row)
