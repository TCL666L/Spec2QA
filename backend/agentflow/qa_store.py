import asyncio
import json
from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

from docx import Document
from openpyxl import Workbook

from agentflow.agents.office_files import append_row, clean_text, format_sheet
from agentflow.core.llm import TaskError
from agentflow.qa_schema import Evidence, QAInput, Revision

QA_TABLES = '''
CREATE TABLE IF NOT EXISTS qa_tasks (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id), request TEXT NOT NULL, evidence TEXT
);
CREATE TABLE IF NOT EXISTS qa_versions (
    task_id TEXT NOT NULL REFERENCES qa_tasks(task_id), version INTEGER NOT NULL,
    revision TEXT NOT NULL, origin TEXT NOT NULL, created_at TEXT NOT NULL, confirmed_at TEXT,
    PRIMARY KEY(task_id, version)
);
CREATE TABLE IF NOT EXISTS qa_artifacts (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, version INTEGER NOT NULL,
    format TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL,
    FOREIGN KEY(task_id, version) REFERENCES qa_versions(task_id, version)
);
CREATE INDEX IF NOT EXISTS qa_artifacts_version ON qa_artifacts(task_id,version);
'''


def office_artifacts(request: QAInput, evidence: Evidence, revision: Revision):
    design, review = revision.design, revision.review
    count = len(design.cases)
    summary = f'用例总数：{count}'
    writer = Document()
    writer.add_heading('测试方案', 0)
    writer.add_paragraph('目标页面 ' + request.target)
    writer.add_paragraph('本方案用于设计与人工确认。用例步骤尚未执行。')
    writer.add_paragraph(summary)
    scopes = {'interface': '页面与提示', 'forms': '表单与业务规则', 'navigation': '导航与可见流程'}
    writer.add_paragraph('测试范围 ' + '、'.join(scopes[item] for item in request.scope))
    writer.add_heading('需求与证据', 1)
    sources = {item.id: item for item in evidence.sources}
    requirements = {item.id: item for item in evidence.requirements}
    for item in evidence.requirements:
        source = sources[item.source_id]
        writer.add_paragraph(clean_text(f'{item.id} {item.title} — {source.name} {source.locator} — {item.quote}'))
    for issue in evidence.ambiguities:
        writer.add_paragraph(clean_text(issue))
    writer.add_heading('实际观察', 1)
    writer.add_paragraph(clean_text(evidence.observation.title or evidence.observation.error or '暂无网页证据。'))
    writer.add_paragraph(clean_text(evidence.observation.excerpt))
    writer.add_heading('测试点', 1)
    for point in design.points:
        writer.add_paragraph(clean_text(point.title + ' ' + '、'.join(point.requirement_ids)))
    writer.add_heading('用例索引', 1)
    for case in design.cases:
        writer.add_paragraph(clean_text(f'{case.id} {case.title}'))
    plan = BytesIO()
    writer.save(plan)

    writer = Document()
    writer.add_heading('用例质量评审报告', 0)
    writer.add_paragraph(summary)
    writer.add_paragraph(f'可关联的需求 {review.covered}/{review.requirement_count} 项。')
    writer.add_paragraph(f'评审结论 {review.verdict}。覆盖统计依据需求关联关系。评审不代表实际测试通过率。')
    writer.add_paragraph(f'语义评审结论 {review.semantic.verdict}。' if review.semantic else '没有取得语义评审结果。')
    for finding in review.findings:
        writer.add_paragraph(clean_text(' '.join(filter(None, (finding.code, finding.case_id, finding.detail)))))
    report = BytesIO()
    writer.save(report)

    book = Workbook()
    sheet = book.active
    sheet.title = '测试用例'
    append_row(sheet, ['编号', '模块', '名称', '类型', '优先级', '前置条件', '数据', '步骤', '预期', '断言', '自动化条件', '预期依据'])
    for case in design.cases:
        append_row(sheet, [case.id, case.module, case.title, case.type, case.priority, case.preconditions, case.data,
                           '\n'.join(step.detail for step in case.steps), case.expected,
                           '\n'.join(item.detail for item in case.assertions), '具备' if case.automation_ready else '待补充',
                           '需求依据' if case.expected_basis == 'requirement' else '待确认假设'])
    format_sheet(sheet, [14, 18, 32, 15, 10, 28, 26, 42, 44, 36, 16, 18])
    mapping = book.create_sheet('需求映射')
    append_row(mapping, ['用例', '需求编号', '需求', '原文', '文档与定位'])
    for case in design.cases:
        for key in case.requirement_ids:
            req = requirements.get(key)
            source = sources.get(req.source_id) if req else None
            append_row(mapping, [case.id, key, req.title if req else '引用待核对', req.quote if req else '',
                                 f'{source.name} · {source.locator}' if source else ''])
    format_sheet(mapping, [18, 16, 28, 62, 34])
    notes = book.create_sheet('评审结果')
    append_row(notes, ['用例', '检查', '结果'])
    append_row(notes, ['', '用例总数', count])
    append_row(notes, ['', '整体评审', review.verdict])
    for finding in review.findings:
        append_row(notes, [finding.case_id, finding.code, finding.detail])
    format_sheet(notes, [18, 18, 68])
    pending = book.create_sheet('待确认事项')
    append_row(pending, ['用例', '问题'])
    for case in design.cases:
        for issue in case.questions:
            append_row(pending, [case.id, issue])
    for issue in evidence.ambiguities:
        append_row(pending, ['', issue])
    format_sheet(pending, [18, 76])
    workbook = BytesIO()
    book.save(workbook)
    return [('docx', '测试方案.docx', plan.getvalue()), ('xlsx', '测试用例.xlsx', workbook.getvalue()),
            ('docx', '用例质量评审报告.docx', report.getvalue())]


class QAStore:
    def __init__(self, tasks):
        self.tasks = tasks

    async def get(self, task_id, version=None):
        key = str(task_id)
        async with self.tasks.lock:
            rows = await self.tasks.db.execute_fetchall('SELECT * FROM qa_tasks WHERE task_id=?', (key,))
            if not rows:
                return None
            versions = await self.tasks.db.execute_fetchall('''SELECT version,origin,created_at,confirmed_at FROM qa_versions
                WHERE task_id=? ORDER BY version DESC''', (key,))
            if version is None and versions:
                version = versions[0]['version']
            revisions = await self.tasks.db.execute_fetchall('SELECT revision FROM qa_versions WHERE task_id=? AND version=?', (key, version))
            files = await self.tasks.db.execute_fetchall('''SELECT id,format,name,size FROM qa_artifacts
                WHERE task_id=? AND version=? ORDER BY name''', (key, version))
        return {'request': json.loads(rows[0]['request']), 'evidence': json.loads(rows[0]['evidence'] or 'null'),
                'versions': [dict(item) for item in versions], 'version': version,
                'revision': json.loads(revisions[0]['revision']) if revisions else None, 'files': [dict(item) for item in files]}

    async def save_evidence(self, task_id, evidence: Evidence):
        async with self.tasks.transaction():
            await self.tasks.db.execute('UPDATE qa_tasks SET evidence=? WHERE task_id=?', (evidence.model_dump_json(), str(task_id)))

    async def save_versions(self, task_id, request, evidence, revisions: list[Revision], origin, expected):
        prepared = []
        for revision in revisions:
            artifacts = await asyncio.to_thread(office_artifacts, request, evidence, revision)
            prepared.append((revision, artifacts))
        key = str(task_id)
        async with self.tasks.transaction():
            rows = await self.tasks.db.execute_fetchall('SELECT COALESCE(MAX(version),0) AS latest FROM qa_versions WHERE task_id=?', (key,))
            if rows[0]['latest'] != expected:
                raise TaskError('已有新版本，请刷新后重试。')
            for index, (revision, artifacts) in enumerate(prepared, 1):
                version = expected + index
                await self.tasks.db.execute('INSERT INTO qa_versions VALUES (?,?,?,?,?,NULL)',
                                            (key, version, revision.model_dump_json(), origin if index == 1 else '修订',
                                             datetime.now(UTC).isoformat()))
                for form, filename, content in artifacts:
                    await self.tasks.db.execute('INSERT INTO qa_artifacts VALUES (?,?,?,?,?,?,?)',
                                                (str(uuid4()), key, version, form, filename, len(content), content))

    async def confirm(self, task_id, version):
        async with self.tasks.transaction():
            cursor = await self.tasks.db.execute('''UPDATE qa_versions SET confirmed_at=COALESCE(confirmed_at, ?)
                WHERE task_id=? AND version=? AND version=(SELECT MAX(version) FROM qa_versions WHERE task_id=?)''',
                (datetime.now(UTC).isoformat(), str(task_id), version, str(task_id)))
            if cursor.rowcount != 1:
                raise TaskError('版本不存在或已有更新，请刷新后确认。')

    async def recent_reviews(self):
        async with self.tasks.lock:
            rows = await self.tasks.db.execute_fetchall('''SELECT q.task_id,t.prompt,q.version,q.origin,q.created_at,q.confirmed_at,
                json_extract(q.revision,'$.review.verdict') AS verdict FROM qa_versions q JOIN tasks t ON t.id=q.task_id
                ORDER BY q.created_at DESC LIMIT 24''')
        return [dict(item) for item in rows]
