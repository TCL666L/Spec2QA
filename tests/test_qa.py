import asyncio
from io import BytesIO
from uuid import uuid4

import aiosqlite
import pytest
from docx import Document
from openpyxl import load_workbook
from pydantic import ValidationError

from agentflow.agents import test_design
from agentflow.agents.test_design import normalize_design, rules_for
from agentflow.core.llm import TaskError
from agentflow.integrations.messages import IncomingMessage
from agentflow.qa_browser import authorized_target
from agentflow.qa_schema import Design, Evidence, QAInput, Revision, SemanticReview
from agentflow.qa_store import QAStore, office_artifacts
from agentflow.schemas import TaskInput
from agentflow.settings import Settings
from agentflow.storage import TaskStore

BASE = 'http://127.0.0.1:8765/login'


def input_for(**overrides):
    return QAInput.model_validate({
        'target': BASE, 'prompt': 'Design functional tests', 'approach': 'requirements',
        'scope': ['forms'], 'authorized': True, **overrides,
    })


@pytest.mark.parametrize('blocked', (
    'http://127.0.0.1:8000/login', 'http://localhost:8765/login', 'http://127.0.0.1:8765/login?submit=1',
    'https://example.com.evil.invalid/', 'https://example.com:8443/', 'https://permitted:password@example.com/',
    'http://example.com/', 'https://example.com/#fragment', 'file:///document',
))
def test_qa_target_refuses_out_of_scope_urls(blocked):
    with pytest.raises(TaskError):
        authorized_target(blocked, Settings(browser_allowed_domains='example.com'))


def test_qa_exact_allowed_urls_and_consent():
    settings = Settings(browser_allowed_domains='example.com')
    assert authorized_target(BASE, settings) == BASE
    assert authorized_target('https://example.com/form', settings) == 'https://example.com/form'
    with pytest.raises(ValidationError):
        input_for(authorized=False)


def fixture():
    source = '密码长度允许 6 至 12 字符，包含两个端点。'
    evidence = Evidence.model_validate({
        'requirements': [
            {'id': 'R-001', 'title': '长度区间', 'rule': source, 'source_id': 'S1', 'quote': source,
             'boundary': {'field': '密码', 'minimum': 6, 'maximum': 12, 'unit': '字符'}},
            {'id': 'R-002', 'title': '必填规则', 'rule': '用户名是必填项。', 'source_id': 'S1', 'quote': '用户名是必填项。'},
        ],
        'sources': [{'id': 'S1', 'name': '演示需求.md', 'locator': '段落 1', 'content': source + '用户名是必填项。'}],
        'ambiguities': [], 'observation': {'url': BASE, 'status': 200, 'elements': [
            {'id': 'E1', 'role': 'password', 'label': '密码', 'locator': '#password'},
        ]},
    })
    design = Design.model_validate({
        'plan': '核验边界', 'points': [{'title': '密码长度', 'requirement_ids': ['R-001']}],
        'cases': [{'id': 'TC-001', 'requirement_ids': ['R-001'], 'module': '登录', 'title': '合法下限',
                   'type': 'boundary', 'priority': 'P1', 'preconditions': '打开登录页', 'data': '密码=abc123（6 字符）',
                   'steps': [{'action': 'enter', 'detail': '在密码框输入 abc123。', 'element_id': 'E1'}],
                   'expected': '格式通过', 'expected_basis': 'requirement', 'automation_ready': True,
                   'assertions': [{'kind': 'validation', 'detail': '格式有效'}],
                   'boundary': {'requirement_id': 'R-001', 'value': 6, 'expected_allowed': True}}],
    })
    return evidence, design


def test_qa_deterministic_review_detects_independent_errors():
    evidence, design = fixture()
    good = design.cases[0]
    middle = good.model_copy(update={'id': 'MIDDLE', 'data': '8 字符', 'boundary': good.boundary.model_copy(update={'value': 8})})
    wrong = good.model_copy(update={'id': 'WRONG', 'data': '5 字符', 'boundary': good.boundary.model_copy(update={'value': 5})})
    unknown = good.model_copy(update={'id': 'ABSENT', 'data': '不同条件', 'requirement_ids': ['R-999'], 'boundary': None})
    duplicate = good.model_copy(update={'id': 'DUPLICATE'})
    revised = design.model_copy(update={'cases': [good, middle, wrong, unknown, duplicate]})
    review = rules_for(evidence, revised)
    findings = {(item.code, item.case_id) for item in review.findings}
    assert {('reference', 'ABSENT'), ('duplicate', 'DUPLICATE'), ('expected', 'WRONG'),
            ('coverage', ''), ('boundary', 'MIDDLE')} <= findings
    assert not any(item.case_id == good.id for item in review.findings)
    assert normalize_design(evidence, revised).cases[3].expected_basis == 'assumption'


def test_qa_related_requirement_does_not_turn_an_assumption_into_a_fact():
    evidence, design = fixture()
    case = design.cases[0].model_copy(update={'expected_basis': 'assumption', 'automation_ready': True})
    normalized = normalize_design(evidence, design.model_copy(update={'cases': [case]}))
    assert normalized.cases[0].expected_basis == 'assumption'
    assert not normalized.cases[0].automation_ready
    assert rules_for(evidence, normalized).covered == 0


def test_qa_exploratory_boundary_without_requirement_is_pending(monkeypatch):
    evidence, design = fixture()
    evidence = evidence.model_copy(update={'requirements': []})
    original = design.cases[0]
    case = original.model_copy(update={'expected_basis': 'assumption', 'requirement_ids': [],
                                       'boundary': original.boundary.model_copy(update={'requirement_id': 'E1'})})
    design = design.model_copy(update={'cases': [case], 'points': [design.points[0].model_copy(update={'requirement_ids': []})]})
    rules = rules_for(evidence, design)
    assert rules.verdict == 'human_review'
    assert rules.findings == []

    async def judge(*args):
        return SemanticReview(verdict='revise', reason='没有正式需求。', findings=[
            {'code': 'boundary', 'case_id': case.id, 'detail': '正式需求缺失。'},
        ])

    monkeypatch.setattr(test_design, 'structured', judge)
    result = asyncio.run(test_design.review_design(Settings(), evidence, design, lambda value: value))
    assert result.review.verdict == 'human_review'
    assert result.review.findings[0].code == 'unconfirmed'
    assert result.design.cases[0].expected_basis == 'assumption'
    assert not result.design.cases[0].automation_ready


@pytest.mark.parametrize(('data', 'step', 'expected', 'code'), [
    ('密码=abc12（声称为 6 字符）', '在密码框输入 abc12。', '格式通过', 'consistency'),
    ('密码=abc123（6 字符）', '在密码框输入 def456。', '格式通过', 'consistency'),
    ('密码=abc123（6 字符）', '在密码框输入 abc123。', '格式拒绝', 'consistency'),
    ('密码=abc123（6 字符）', '在密码框输入 abc123。', '5 字符符合格式要求。', 'consistency'),
    ('密码=abc123（6 字符）', '在密码框输入 abc123。', '格式通过。6 字符和 12 字符均是本用例的数据。', 'unconfirmed'),
    ('准备一个合规密码', '在密码框输入测试数据。', '检查反馈', 'unconfirmed'),
])
def test_qa_boundary_cross_checks_disable_automation(data, step, expected, code):
    evidence, design = fixture()
    original = design.cases[0]
    changed = original.model_copy(update={'data': data, 'expected': expected,
                                          'steps': [original.steps[0].model_copy(update={'detail': step})]})
    modified = design.model_copy(update={'cases': [changed]})
    review = rules_for(evidence, modified)
    assert any(finding.code == code and finding.case_id == changed.id for finding in review.findings)
    updated = normalize_design(evidence, modified, review.findings).cases[0]
    assert not updated.automation_ready
    assert updated.questions
    assert normalize_design(evidence, design, rules_for(evidence, design).findings).cases[0].automation_ready


def test_qa_boundary_without_structured_value_cannot_be_automation_ready():
    evidence, design = fixture()
    case = design.cases[0].model_copy(update={'requirement_ids': ['R-002'], 'boundary': None})
    design = design.model_copy(update={'cases': [case]})
    review = rules_for(evidence, design)
    assert any(finding.code == 'unconfirmed' and finding.case_id == case.id for finding in review.findings)
    assert not normalize_design(evidence, design, review.findings).cases[0].automation_ready


def test_qa_exports_agree_with_structured_case_count():
    evidence, design = fixture()
    design = design.model_copy(update={'plan': '共设计 99 条用例。'})
    review = rules_for(evidence, design).model_copy(update={'semantic': SemanticReview(
        verdict='revise', reason='生成了 88 个用例。', findings=[],
    )})
    reports = office_artifacts(input_for(), evidence, Revision(design=design, review=review))
    for form, _, content in reports:
        if form == 'docx':
            lines = [paragraph.text for paragraph in Document(BytesIO(content)).paragraphs]
            assert '用例总数：1' in lines
            assert not any('99 条用例' in line or '88 个用例' in line for line in lines)
        else:
            with BytesIO(content) as raw:
                book = load_workbook(raw, read_only=True)
                assert book['测试用例'].max_row - 1 == 1
                assert ('', '用例总数', 1) in [
                    (case_id or '', topic, value) for case_id, topic, value in book['评审结果'].values
                ]
                book.close()


def test_qa_documents_durable_and_download_task_scoped(tmp_path):
    evidence, design = fixture()
    revision = Revision(design=design, review=rules_for(evidence, design))
    request = input_for()
    artifacts = office_artifacts(request, evidence, revision)
    for file_type, _, content in artifacts:
        if file_type == 'docx':
            assert len(Document(BytesIO(content)).paragraphs) > 3
        else:
            book = load_workbook(BytesIO(content), read_only=True)
            assert '需求映射' in book.sheetnames
            assert next(book['需求映射'].values)[0] == '用例'
            book.close()

    async def exercise():
        path = tmp_path / 'qa.sqlite3'
        async with aiosqlite.connect(path) as db:
            store = TaskStore(db)
            await store.setup()
            task = await store.create(IncomingMessage('web', TaskInput(mode='qa', prompt=request.prompt), qa=request))
            qa = QAStore(store)
            await qa.save_evidence(task.id, evidence)
            await qa.save_versions(task.id, request, evidence, [revision], '生成', 0)
            with pytest.raises(TaskError):
                await qa.save_versions(task.id, request, evidence, [revision], '过期修改', 0)
            await qa.confirm(task.id, 1)
        async with aiosqlite.connect(path) as db:
            store = TaskStore(db)
            await store.setup()
            result = await QAStore(store).get(task.id)
            assert result['versions'][0]['confirmed_at']
            assert len(result['files']) == 3
            for item in result['files']:
                assert await store.get_file(task.id, item['id'])
                assert await store.get_file(uuid4(), item['id']) is None

    asyncio.run(exercise())
