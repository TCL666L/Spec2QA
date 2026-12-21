import asyncio

import pytest

from agentflow.core.llm import TaskError
from agentflow.qa_execution import Blocked, BrowserAction, CaseDraft, check_network, pytest_script, run_case, validate_case
from agentflow.qa_page import PageBoundary, authorized_url, relative_url
from agentflow.qa_schema import Evidence, TestCase as DesignCase
from agentflow.settings import Settings

TARGET = 'http://127.0.0.1:8765/login'


@pytest.mark.parametrize('url', (
    'http://127.0.0.1:8000/login', 'file:///test', 'http://127.0.0.1:8765/%2e%2e/login',
    'https://example.com/delete', 'https://example.com/?action=delete', 'https://example.com/?api_key=value',
    'https://example.com.evil.invalid/login', 'https://user:secret@example.com/login',
))
def test_dynamic_url_blocks_unsafe_targets(url):
    with pytest.raises(TaskError):
        authorized_url(url, Settings(browser_allowed_domains='example.com'))


def test_dynamic_url_navigation_and_form_use_independent_consent():
    settings = Settings(browser_allowed_domains='example.com', qa_form_endpoints='https://example.com/form-submit')
    url = 'http://127.0.0.1:8766/booking-live?team=demo#preview'
    assert authorized_url(url, settings) == url
    assert relative_url(url, '/booking-live?team=other#result', settings).endswith('?team=other#result')
    with pytest.raises(TaskError):
        relative_url(url, '//example.com/login', settings)
    with pytest.raises(TaskError):
        PageBoundary(TARGET, settings, None).arm('post', TARGET)
    boundary = PageBoundary('https://example.com/form', settings, None, allow_submit=True)
    boundary.arm('post', 'https://example.com/form-submit')
    with pytest.raises(TaskError):
        boundary.arm('post', 'https://example.com/form-other')


def sample():
    evidence = Evidence.model_validate({
        'requirements': [{'id': 'R1', 'source_id': 'U1', 'title': '密码规则', 'quote': '密码 6 至 12 字符。',
                          'rule': '密码 6 至 12 字符。', 'boundary': {'unit': '字符', 'field': '密码', 'minimum': 6, 'maximum': 12}}],
        'ambiguities': [], 'sources': [],
        'observation': {'url': TARGET, 'status': 200, 'elements': [
            {'id': 'E1', 'role': 'password', 'label': '密码', 'locator': '#password'},
        ]},
    })
    design = DesignCase.model_validate({
        'id': 'T1', 'requirement_ids': ['R1'], 'module': '登录', 'title': '检查密码长度',
        'type': 'boundary', 'priority': 'P1', 'preconditions': '公开测试环境', 'data': '密码=Abc123。',
        'expected': '实际值为 Abc123。', 'expected_basis': 'requirement',
        'steps': [{'action': 'enter', 'detail': '输入 Abc123'}],
        'assertions': [{'kind': 'value', 'detail': '实际值为 Abc123'}],
        'boundary': {'requirement_id': 'R1', 'value': 6, 'expected_allowed': True},
    })
    draft = CaseDraft.model_validate({
        'id': 'T1', 'steps': [{'op': 'fill', 'selector': '#password', 'value': 'Abc123', 'boundary_input': True}],
        'assertions': [{'op': 'value', 'selector': '#password', 'expected': 'Abc123'}],
    })
    return evidence, design, draft


def test_script_plan_retains_reviewed_boundary_and_full_input():
    evidence, design, draft = sample()
    settings = Settings()
    plan = validate_case(draft, design, evidence, TARGET, settings)
    assert not plan.issues
    script = pytest_script(TARGET, [plan])
    compile(script, 'test_generated.py', 'exec')
    assert 'execute_exported' in script and 'SPEC2QA_AUTHORIZED' in script
    short_step = draft.steps[0].model_copy(update={'value': 'Abc12'})
    invalid = validate_case(draft.model_copy(update={'steps': [short_step]}), design, evidence, TARGET, settings)
    assert any('结构化边界' in item for item in invalid.issues)


@pytest.mark.parametrize('variant', ['matching_form', 'other_form', 'duplicate_label', 'explicit_qualified_control'])
def test_form_qualified_requirement_requires_a_unique_observed_field(variant):
    evidence, design, draft = sample()
    evidence.requirements[0].boundary.field = '注册会员编号长度'
    evidence.observation.title = '注册 · 演示'
    control = evidence.observation.elements[0]
    control.label, control.role, control.locator = '会员编号', 'text', '#member'
    draft.steps[0].selector = draft.assertions[0].selector = '#member'
    design.data = '会员编号=Abc123。'
    if variant == 'other_form':
        evidence.observation.title = '登录 · 演示'
    elif variant != 'matching_form':
        label = '会员编号' if variant == 'duplicate_label' else '注册会员编号'
        evidence.observation.elements.append(control.model_copy(update={'id': 'E2', 'label': label, 'locator': '#other'}))
    plan = validate_case(draft, design, evidence, TARGET, Settings())
    assert bool(plan.issues) == (variant != 'matching_form')


def test_missing_assertions_and_unconfirmed_plan_do_not_open_browser():
    evidence, design, draft = sample()
    settings = Settings()
    draft = draft.model_copy(update={'assertions': []})
    plan = validate_case(draft, design, evidence, TARGET, settings)
    assert '缺少有效断言。' in plan.issues
    for stored in (plan, plan.model_copy(update={'issues': []})):
        result = asyncio.run(run_case(None, settings, TARGET, stored, False, None, None))
        assert result['status'] == 'skipped' and not result['steps']


def test_preflight_blocks_ambiguous_visibility_after_navigation():
    evidence, design, draft = sample()
    element = draft.assertions[0].model_copy(update={'op': 'visible', 'expected': ''})
    navigation = draft.assertions[0].model_copy(update={'op': 'url', 'selector': '', 'expected': '/products'})
    design = design.model_copy(update={'expected': '进入 /products'})
    modified = draft.model_copy(update={'assertions': [navigation, element]})
    report = validate_case(modified, design, evidence, TARGET, Settings())
    assert any(issue.startswith('跨页') for issue in report.issues)


@pytest.mark.parametrize('variant, message', [
    ('swapped', '数据、DOM 控件与实际操作不一致'),
    ('missing', '遗漏必需输入'),
    ('overwritten', '重复写入或覆盖'),
    ('unknown', '待人工确认'),
])
def test_boundaries_require_the_correct_dom_field_and_all_inputs(variant, message):
    evidence, design, draft = sample()
    rule = evidence.requirements[0]
    rule.boundary.field = '订单备注长度'
    evidence.observation.elements[0].label = '订单备注'
    evidence.observation.elements[0].locator = '#details'
    evidence.observation.elements[0].role = 'textarea'
    aliases = evidence.observation.elements[0].model_copy(update={'id': 'E2', 'label': '取件代码', 'locator': '#pickup', 'role': 'text'})
    evidence.observation.elements.append(aliases)
    design.data = '取件代码=demo；订单备注=Abc123。'
    steps = [
        BrowserAction(op='fill', selector='#pickup', value='demo'),
        BrowserAction(op='fill', selector='#details', value='Abc123', boundary_input=True),
    ]
    assert not validate_case(draft.model_copy(update={'steps': steps}), design, evidence, TARGET, Settings()).issues
    if variant == 'swapped':
        steps[0].selector, steps[1].selector = steps[1].selector, steps[0].selector
    elif variant == 'missing':
        steps.pop(0)
    elif variant == 'overwritten':
        steps.append(BrowserAction(op='fill', selector='#details', value='demo'))
    else:
        steps[0].selector = '#unobserved'
    result = validate_case(draft.model_copy(update={'steps': steps}), design, evidence, TARGET, Settings())
    assert any(message in issue for issue in result.issues)


def test_network_denial_is_sticky_and_prevents_a_following_success():
    scope = PageBoundary(TARGET, Settings(), None)
    scope.phase = 'assert'
    scope.deny('First refusal', 'GET', 'fetch')
    scope.phase = 'final'
    scope.deny('Second refusal', 'POST', 'fetch')
    with pytest.raises(Blocked, match='First refusal'):
        check_network(scope)
    assert scope.denial['phase'] == 'assert'
