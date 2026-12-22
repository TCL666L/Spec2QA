"""Versioned execution plans and real browser runs using the shared task and SSE store."""

import asyncio
import json
from io import BytesIO
from typing import TypedDict
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from docx import Document
from docx.shared import Inches
from langgraph.graph import END, START, StateGraph
from openpyxl import Workbook

from agentflow.agents.office_files import append_row, clean_text, format_sheet
from agentflow.agents.smart import structured
from agentflow.core.llm import TaskError
from agentflow.integrations.messages import IncomingMessage
from agentflow.qa_execution import (
    CaseDraft, CasePlan, DefectJudgment, PlanDraft, PlanRequest, RunRequest, compile_reviewed_case,
    confirmed_repair, input_bindings, normalize_plan_paths,
    run_case, summarize, validate_case,
)
from agentflow.qa_page import LAUNCH_ARGS, authorized_url
from agentflow.qa_schema import Evidence, Revision
from agentflow.schemas import TaskInput
from agentflow.storage import now

EXECUTION_TABLES = '''
CREATE TABLE IF NOT EXISTS qa_run_plans (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES qa_tasks(task_id),
    version INTEGER NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qa_runs (
    id TEXT PRIMARY KEY REFERENCES tasks(id), plan_id TEXT NOT NULL REFERENCES qa_run_plans(id),
    target TEXT NOT NULL, previous_id TEXT, selected TEXT NOT NULL, allow_submit INTEGER NOT NULL,
    results TEXT NOT NULL DEFAULT '[]', diagnostics TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS qa_run_plan_task ON qa_run_plans(task_id);
'''


class RunState(TypedDict, total=False):
    rows: list[dict]
    diagnostics: list[dict]


class ScriptState(TypedDict, total=False):
    draft: PlanDraft


def execution_reports(target, rows, diagnostics, screenshots):
    totals = summarize(rows)
    doc = Document()
    doc.add_heading('软件功能测试报告', 0)
    doc.add_paragraph(clean_text(target))
    doc.add_paragraph(f"通过 {totals['passed']}，断言失败 {totals['failed']}，执行错误 {totals['error']}，阻塞或跳过 {totals['skipped']}。")
    if totals.get('observed'):
        doc.add_paragraph(f"完成探索观察 {totals['observed']} 项。")
    for row in rows:
        doc.add_heading(clean_text(f"{row['id']} {row['title']}"), 2)
        doc.add_paragraph(clean_text(f"{row['status']} · {row['elapsed_ms']} ms · {row['reason']} · {row['url']}"))
        if row.get('observation'):
            doc.add_paragraph(clean_text(row['observation']))
        for check in row['checks']:
            doc.add_paragraph(clean_text(f"{check['op']} · 预期 {check['expected']} · 实际 {check['actual']}"))
    doc.add_heading('缺陷与诊断', 1)
    for item in diagnostics:
        doc.add_heading(clean_text(f"{item['id']} · {item['category']} · {item['severity']}"), 2)
        doc.add_paragraph(clean_text('用例 ' + '、'.join(item['case_ids'])))
        for requirement in item['requirements']:
            doc.add_paragraph(clean_text(f"{requirement['id']} {requirement['locator']} {requirement['quote']}"))
        doc.add_paragraph(clean_text(f"预期 {item['check']['expected']}。实际 {item['check']['actual']}。{item['reason']}"))
        doc.add_paragraph(clean_text('复现步骤 ' + ' → '.join(item['steps'])))
        if png := screenshots.get(item['screenshot']):
            doc.add_picture(BytesIO(png), width=Inches(5.6))
    word = BytesIO()
    doc.save(word)
    book = Workbook()
    sheet = book.active
    sheet.title = '执行结果'
    append_row(sheet, ['用例', '名称', '状态', '耗时 ms', '证据 URL', '原因', '截图编号', '探索观察'])
    checks = book.create_sheet('实际断言')
    append_row(checks, ['用例', '断言', '预期', '实际', '通过'])
    defects = book.create_sheet('缺陷与诊断')
    append_row(defects, ['编号', '用例', '类别', '严重程度', '需求原文', '预期', '实际', '截图编号', '复现步骤', '诊断'])
    for row in rows:
        append_row(sheet, [row['id'], row['title'], row['status'], row['elapsed_ms'], row['url'], row['reason'],
                           ', '.join(map(str, row['screenshots'])), row.get('observation', '')])
        for check in row['checks']:
            append_row(checks, [row['id'], check['op'], check['expected'], check['actual'], check['passed']])
    for item in diagnostics:
        append_row(defects, [item['id'], '、'.join(item['case_ids']), item['category'], item['severity'],
                             '\n'.join(req['quote'] for req in item['requirements']), item['check']['expected'],
                             item['check']['actual'], item['screenshot'], ' → '.join(item['steps']), item['reason']])
    format_sheet(sheet, [18, 35, 16, 13, 56, 48, 14, 56])
    format_sheet(checks, [18, 15, 42, 42, 12])
    format_sheet(defects, [18, 26, 18, 16, 65, 36, 36, 15, 50, 55])
    excel = BytesIO()
    book.save(excel)
    return [('docx', '软件功能测试报告.docx', word.getvalue()), ('xlsx', '测试结果与缺陷清单.xlsx', excel.getvalue())]


class ExecutionService:
    def __init__(self, runner):
        self.runner = runner
        self.store = runner.store
        self.settings = runner.settings
        self.active = None
        self.lock = asyncio.Lock()

    def safe(self, data):
        return json.loads(self.runner.redact(json.dumps(data, ensure_ascii=False)))

    async def setup(self):
        await self.store.db.executescript(EXECUTION_TABLES)

    async def close(self):
        if self.active and not self.active.done():
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)

    async def get_plan(self, plan_id):
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('SELECT * FROM qa_run_plans WHERE id=?', (str(plan_id),))
        if not rows:
            raise TaskError('执行计划不存在。')
        row = dict(rows[0])
        return {**json.loads(row.pop('payload')), **row}

    async def create_plan(self, task_id, request: PlanRequest):
        detail = await self.runner.qa.get(task_id, request.version)
        if not detail or not detail['revision']:
            raise TaskError('测试方案版本不存在。')
        version = next(item for item in detail['versions'] if item['version'] == request.version)
        if not version['confirmed_at']:
            raise TaskError('请先确认测试设计版本。')
        evidence = Evidence.model_validate(detail['evidence'])
        revision = Revision.model_validate(detail['revision'])
        source = {case.id: case for case in revision.design.cases}
        if len(set(request.case_ids)) != len(request.case_ids) or not set(request.case_ids) <= source.keys():
            raise TaskError('要转换的用例不存在或重复。')
        target = authorized_url(detail['request']['target'], self.settings)
        approach = detail['request']['approach']
        draft = request.draft
        trace, attempts = [], []

        def checked(candidate, keys):
            by_id = {item.id: item for item in candidate.cases}
            if not set(by_id) <= set(keys) or len(by_id) != len(candidate.cases):
                raise TaskError('执行计划的用例编号超出所选范围或重复。')
            return [validate_case(normalize_plan_paths(by_id.get(key, CaseDraft(id=key, steps=[], assertions=[])),
                                                       target, self.settings),
                                  source[key], evidence, target, self.settings, approach) for key in keys]

        if draft is None:
            compiled, fallback = [], []
            rejected = {}
            for key in request.case_ids:
                try:
                    case = compile_reviewed_case(source[key], evidence, target, self.settings, approach == 'exploration')
                except TaskError as error:
                    rejected[key] = str(error)
                    continue
                if case is None and source[key].expected_basis == 'requirement':
                    fallback.append(key)
                elif case is not None:
                    compiled.append(case)

            async def generate(keys, problems=None):
                async def node(_):
                    bindings = {key: {selector: item.model_dump() for selector, item in
                                      input_bindings(CaseDraft(id=key, steps=[], assertions=[]), source[key], evidence, None)[0].items()}
                                for key in keys}
                    result = await structured(self.settings, 'test_script', PlanDraft, (
                        'Convert approved functional cases to Playwright plans. Preserve every required action and literal data. '
                        'For each case emit all confirmed_inputs exactly once, using the mapped DOM selector and value. '
                        'Use clear for an empty value, select for option labels, fill otherwise. Mark the exact boundary input. '
                        'If source steps include submit, use the observed HTML submit button with op submit, not click or wait. '
                        'Preserve every original assertion including its collection payload, and every approved navigation, click or submit. '
                        'Preserve every exact quoted message and relative URL as an assertion. Use the observed status locator for messages. '
                        'Never reuse an entry-page locator for a destination page. A destination named in a requirement uses '
                        'a supported exact text/URL check or remains unresolved. Never remove or weaken an assertion to pass. '
                        'Use only observed locators and ordinary functional test data. Do not generate security attack payloads.'
                    ), {'cases': [source[key].model_dump(mode='json') for key in keys], 'confirmed_inputs': bindings,
                        'evidence': evidence.model_dump(mode='json'), 'validation_issues': problems}, self.runner.redact)
                    return {'draft': result}
                graph = StateGraph(ScriptState).add_node('script', node).add_edge(START, 'script').add_edge('script', END).compile()
                async for mode, data in graph.astream({}, stream_mode=['updates', 'custom']):
                    if mode == 'updates':
                        output = data['script']['draft']
                    else:
                        trace.append(data[1])
                return output
            model_cases = []
            if fallback:
                try:
                    async with self.runner.slots, asyncio.timeout(min(self.settings.smart_timeout_seconds, 130)):
                        model_cases = (await generate(fallback)).cases
                except (TaskError, TimeoutError):
                    rejected.update({key: '模型未完成旧格式用例的计划转换。' for key in fallback})
            draft = PlanDraft(cases=[*compiled, *model_cases])
            first = checked(draft, request.case_ids)
            attempts.append({'compiled': [case.id for case in compiled],
                             'issues': {item.id: item.issues for item in first}, 'compile_errors': rejected})
            repairable = [item for item in first if item.issues and item.id not in rejected and item.assertions
                          and (approach == 'exploration' or item.source.expected_basis == 'requirement')]
            if repairable:
                try:
                    async with self.runner.slots, asyncio.timeout(50):
                        problems = {item.id: {'issues': item.issues, 'original_steps': [step.model_dump() for step in item.steps],
                                              'original_assertions': [check.model_dump() for check in item.assertions]}
                                    for item in repairable}
                        retry = checked(await generate(list(problems), problems), list(problems))
                    originals = {item.id: item for item in repairable}
                    approved = {}
                    for item in retry:
                        if not item.issues and not confirmed_repair(originals[item.id], item, evidence):
                            item.issues.append('自动修复未保留原断言或表单范围。')
                        if not item.issues:
                            approved[item.id] = item
                    attempts.append({'repair_issues': {item.id: item.issues for item in retry}, 'repaired': list(approved)})
                    draft = PlanDraft(cases=[CaseDraft(id=item.id, steps=item.steps, assertions=item.assertions)
                                             for first_case in first for item in [approved.get(first_case.id, first_case)]])
                except Exception as error:
                    attempts.append({'retry_error': type(error).__name__})
        if self.safe(draft.model_dump(mode='json')) != draft.model_dump(mode='json'):
            raise TaskError('执行计划包含敏感配置值。')
        cases = checked(draft, request.case_ids)
        if request.draft is None:
            for item in cases:
                if item.id in rejected:
                    item.issues.insert(0, rejected[item.id])
        plan_id = str(uuid4())
        payload = {'target': target, 'cases': [case.model_dump(mode='json') for case in cases],
                   'origin': 'manual' if request.draft else 'model', 'trace': trace, 'attempts': attempts}
        async with self.store.transaction():
            await self.store.db.execute('INSERT INTO qa_run_plans VALUES (?,?,?,?,?)',
                                        (plan_id, str(task_id), request.version, now(), json.dumps(payload, ensure_ascii=False)))
        return await self.get_plan(plan_id)

    async def plans(self, task_id, version):
        async with self.store.lock:
            items = await self.store.db.execute_fetchall(
                'SELECT id,payload,created_at FROM qa_run_plans WHERE task_id=? AND version=? ORDER BY created_at DESC LIMIT 20',
                (str(task_id), version),
            )
        return [{'id': item['id'], 'created_at': item['created_at'],
                 'origin': json.loads(item['payload'])['origin']} for item in items]

    async def runs(self, task_id):
        async with self.store.lock:
            items = await self.store.db.execute_fetchall(
                '''SELECT r.id,r.plan_id,r.target,r.previous_id,r.results,p.version,t.status,t.created_at
                FROM qa_runs r JOIN qa_run_plans p ON p.id=r.plan_id JOIN tasks t ON t.id=r.id
                WHERE p.task_id=? ORDER BY t.created_at DESC LIMIT 25''', (str(task_id),))
        return [{**{k: v for k, v in dict(item).items() if k != 'results'}, 'stats': summarize(json.loads(item['results']))}
                for item in items]

    async def get_run(self, run_id):
        async with self.store.lock:
            items = await self.store.db.execute_fetchall(
                '''SELECT r.*,p.task_id,p.version FROM qa_runs r JOIN qa_run_plans p ON p.id=r.plan_id WHERE r.id=?''',
                (str(run_id),))
        if not items:
            raise TaskError('执行记录不存在。')
        result = dict(items[0])
        for key in ('results', 'diagnostics', 'selected'):
            result[key] = json.loads(result[key])
        result['stats'] = summarize(result['results'])
        result['task'] = await self.store.get(run_id)
        if previous := result['previous_id']:
            async with self.store.lock:
                prior = await self.store.db.execute_fetchall('SELECT results FROM qa_runs WHERE id=?', (previous,))
            if prior:
                original = {item['id']: item['status'] for item in json.loads(prior[0]['results'])}
                result['comparison'] = [{'id': row['id'], 'before': original[row['id']], 'after': row['status']}
                                        for row in result['results'] if row['id'] in original]
        return result

    async def start(self, request: RunRequest):
        async with self.lock:
            if self.active and not self.active.done():
                raise TaskError('已有一批用例运行中。')
            plan = await self.get_plan(request.plan_id)
            target = authorized_url(request.target or plan['target'], self.settings)
            if self.runner.redact(target) != target:
                raise TaskError('网址包含敏感配置。')
            if urlsplit(target).path != urlsplit(plan['target']).path:
                raise TaskError('重跑目标必须保留计划的入口路径。')
            prior_id = str(request.previous_run) if request.previous_run else None
            if prior_id:
                prior = await self.get_run(request.previous_run)
                if prior['plan_id'] != str(request.plan_id):
                    raise TaskError('回归须使用原执行计划。')
            by_id = {item['id']: item for item in plan['cases']}
            selected = request.case_ids or list(by_id)
            if not selected or not set(selected) <= by_id.keys() or len(selected) != len(set(selected)):
                raise TaskError('选中的执行用例不存在或重复。')
            task = await self.store.create(IncomingMessage('web', TaskInput(mode='qa_run', prompt=f'功能测试 · {target}')))
            async with self.store.transaction():
                await self.store.db.execute('INSERT INTO qa_runs(id,plan_id,target,previous_id,selected,allow_submit) VALUES (?,?,?,?,?,?)',
                                            (str(task.id), str(request.plan_id), target, prior_id, json.dumps(selected), request.allow_submit))
            self.active = asyncio.create_task(self.run(task.id, plan, target, selected, request.allow_submit))
            return await self.get_run(task.id)

    async def update(self, run_id, key, data):
        assert key in {'results', 'diagnostics'}
        async with self.store.transaction():
            await self.store.db.execute(f'UPDATE qa_runs SET {key}=? WHERE id=?',
                                        (json.dumps(self.safe(data), ensure_ascii=False), str(run_id)))

    async def checked_cases(self, plan, target, selected):
        design = await self.runner.qa.get(UUID(plan['task_id']), plan['version'])
        evidence = Evidence.model_validate(design['evidence'])
        cases = []
        for item in plan['cases']:
            if item['id'] not in selected:
                continue
            stored = CasePlan.model_validate(item)
            draft = CaseDraft(id=stored.id, steps=stored.steps, assertions=stored.assertions)
            checked = validate_case(draft, stored.source, evidence, target, self.settings, design['request']['approach'])
            checked.issues = list(dict.fromkeys([*stored.issues, *checked.issues]))
            cases.append(checked)
        return cases

    async def run(self, run_id, plan, target, selected, allow_submit):
        from playwright.async_api import async_playwright

        cases = []
        count = 0
        images = {}
        rows = []

        async def log(case_id, entry):
            await self.store.event(run_id, 'browser', self.safe({'case_id': case_id, **entry}))

        async def capture(data):
            nonlocal count
            count += 1
            await self.store.screenshot(run_id, count, data)
            images[count] = data
            return count

        async def execute(_):
            await self.store.event(run_id, 'agent', {'agent': 'playwright', 'status': 'running', 'message': '在隔离浏览器中执行用例'})
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True, executable_path=self.settings.browser_executable_path,
                                                           args=LAUNCH_ARGS)
                try:
                    for case in cases:
                        rows.append(await run_case(browser, self.settings, target, case, allow_submit, log, capture))
                        await self.update(run_id, 'results', rows)
                        await self.store.event(run_id, 'step', {'case_id': case.id, 'status': rows[-1]['status']})
                finally:
                    await browser.close()
            return {'rows': rows}

        async def diagnose(state):
            await self.store.event(run_id, 'agent', {'agent': 'test_defect', 'status': 'running', 'message': '对比需求原文和实际断言'})
            return {'diagnostics': await self.diagnose(run_id, plan, target, cases, self.safe(state['rows']))}

        async def report(state):
            files = await asyncio.to_thread(execution_reports, target, self.safe(state['rows']), state['diagnostics'], images)
            for kind, name, content in files:
                await self.store.save_file(run_id, kind, name, content)
            return {}

        graph = StateGraph(RunState)
        graph.add_node('execute', execute)
        graph.add_node('diagnose', diagnose)
        graph.add_node('report', report)
        graph.add_edge(START, 'execute')
        graph.add_edge('execute', 'diagnose')
        graph.add_edge('diagnose', 'report')
        graph.add_edge('report', END)
        await self.store.set_status(run_id, 'running')
        try:
            async with asyncio.timeout(self.settings.smart_timeout_seconds):
                cases.extend(await self.checked_cases(plan, target, selected))
                await graph.compile().ainvoke({'rows': []})
            totals = summarize(rows)
            observed = totals.get('observed', 0)
            outcome = 'succeeded' if totals['passed'] + observed == len(cases) else 'partial' if rows else 'failed'
            result = f"通过 {totals['passed']}，断言失败 {totals['failed']}，错误 {totals['error']}，跳过 {totals['skipped']}。"
            if observed:
                result += f'完成探索观察 {observed} 项。'
            await self.store.set_status(run_id, outcome, result=result)
        except asyncio.CancelledError:
            await self.store.set_status(run_id, 'partial' if rows else 'failed', error='执行服务已停止。')
            raise
        except Exception as error:
            reason = str(error) if isinstance(error, TaskError) else f'执行流程中断（{type(error).__name__}）。'
            await self.store.set_status(run_id, 'partial' if rows else 'failed', error=self.runner.redact(reason))

    async def diagnose(self, run_id, plan, target, cases, rows):
        detail = await self.runner.qa.get(UUID(plan['task_id']), plan['version'])
        evidence = Evidence.model_validate(detail['evidence'])
        sources = {item.id: item for item in evidence.sources}
        results, groups = [], {}
        selected = {item.id: item for item in cases}
        for row in rows:
            if row['status'] != 'failed':
                if row['status'] in {'error', 'skipped'}:
                    last = row['steps'][-1] if row['steps'] else {}
                    category = ('environment' if last.get('op') in {'open', 'navigate'} else 'script') if row['status'] == 'error' else 'unclear'
                    results.append({'id': f'NOTE-{len(results) + 1:03d}', 'case_ids': [row['id']],
                                    'check': {'op': last.get('op', 'preflight'), 'expected': '完成已确认的操作',
                                              'actual': row['reason'], 'passed': False},
                                    'requirements': [], 'screenshot': row['screenshots'][-1] if row['screenshots'] else None,
                                    'steps': [], 'category': category, 'severity': 'low', 'reason': row['reason']})
                    await self.update(run_id, 'diagnostics', results)
                continue
            check = next((item for item in row['checks'] if not item['passed']), None)
            if not check:
                continue
            key = (check['op'], check['selector'], check['expected'], check['actual'])
            if key in groups:
                groups[key]['case_ids'].append(row['id'])
                await self.update(run_id, 'diagnostics', results)
                continue
            requirements = [{'id': req.id, 'quote': req.quote,
                             'locator': f'{sources[req.source_id].name} · {sources[req.source_id].locator}'}
                            for req in evidence.requirements if req.id in row['requirement_ids'] and req.source_id in sources]
            steps = [f'打开测试入口 {target}'] + [
                f'{item.op} {item.selector} {item.value}'.strip() for item in selected[row['id']].steps
            ]
            item = {'id': f'FIND-{len(results) + 1:03d}', 'case_ids': [row['id']], 'check': check, 'requirements': requirements,
                    'screenshot': row['screenshots'][-1] if row['screenshots'] else None, 'steps': steps,
                    'category': 'unclear', 'severity': 'medium', 'reason': '等待人工确认。'}
            if requirements and item['screenshot'] and len(results) < 6:
                try:
                    await self.store.event(run_id, 'tool', {'agent': 'test_defect', 'tool': 'llm.structured', 'case_id': row['id']})
                    judgment = await structured(self.settings, 'test_defect', DefectJudgment, (
                        'Classify this observed functional assertion mismatch. Product only if the exact expected behavior is '
                        'supported by the provided requirement quotation and the browser observation is clear. Otherwise choose '
                        'script, environment, or unclear. Do not invent evidence or change any assertion.'
                    ), item, self.runner.redact)
                    item.update(judgment.model_dump())
                except Exception:
                    item['reason'] = '模型诊断未完成，保留原始断言与截图供人工核对。'
            results.append(item)
            groups[key] = item
            await self.update(run_id, 'diagnostics', results)
        return results
