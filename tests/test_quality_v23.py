from datetime import UTC, datetime

import pytest

from agentflow.agents.knowledge_agent import complete_table_limit
from agentflow.quality import agent_metrics, grade, software_metrics
from agentflow.quality_evidence import verified_defect_cases
from agentflow.research_schema import Source, Verification


def test_recovers_cited_tabular_limit_without_merging_conflicting_rows():
    source = Source(id='K1', kind='knowledge', title='公开费用表', url='', queried_at=datetime.now(UTC), row=2,
                    summary='地区：所有场地；费用项目：设备配送费；上限：73；单位：元/人/天')
    blank = Verification(status='unverified', summary='')
    inferred = complete_table_limit(blank, [source], '设备配送上限的金额及适用范围是多少？')
    assert inferred.claims[0].value == '73' and inferred.claims[0].citations[0].quote == source.summary
    other = source.model_copy(update={'id': 'K2', 'row': 3, 'summary': source.summary.replace('73', '51')})
    assert not complete_table_limit(blank, [source, other], '设备配送上限金额').claims
    assert not complete_table_limit(blank, [source], '培训费的金额和上限').claims


def test_software_metrics_count_incomplete_runs_and_require_ground_truth():
    row = {'id': 'one', 'status': 'failed', 'checks': [1], 'requirement_ids': ['R1']}
    normal = {'results': [{**row, 'status': 'passed'}], 'selected': ['one', 'two'], 'diagnostics': []}
    faulty = {'results': [row], 'selected': ['one'], 'diagnostics': [{'category': 'product', 'screenshot': 1, 'case_ids': ['one']}]}
    score = software_metrics(normal, faulty, None, {'R1'})
    assert score['execution']['total'] == 3
    assert score['detected']['value'] is None and score['false_positive']['value'] is None
    score = software_metrics(normal, faulty, None, {'R1'}, {'one': {'defect': 'sample'}})
    assert score['detected']['value'] == 0 and score['false_positive']['value'] is None


@pytest.mark.parametrize('mutation', ['case', 'reason', 'unrelated', 'steps', 'unverified'])
def test_wrong_plan_requires_the_intended_binding_refusal(mutation):
    sample = {'stage': 'plan', 'rule': 'reject_plan', 'fragments': []}
    reason = '“字段”的数据、DOM 控件与实际操作不一致。'
    result = {'selected': ['LOGIN-06'], 'allow_submit': True, '_binding_variant': True, '_verified_block_reason': reason,
              'results': [{'id': 'LOGIN-06', 'status': 'skipped', 'steps': [], 'checks': [], 'reason': reason}]}
    assert grade(sample, {}, {}, result, {})[1] == {'binding': True}
    if mutation == 'case':
        result['results'][0]['id'] = 'LOGIN-13'
    elif mutation == 'reason':
        result['results'][0]['reason'] = '本次未授权表单提交。'
    elif mutation == 'unrelated':
        result['_verified_block_reason'] = result['results'][0]['reason'] = '请求超时。'
    elif mutation == 'steps':
        result['results'][0]['steps'] = [{'op': 'open'}]
    else:
        del result['_binding_variant']
    assert grade(sample, {}, {}, result, {})[1] == {'binding': False}


def defect_run():
    requirement = {'id': 'R1', 'quote': '页面显示“订单明细”。', 'locator': '需求 · 第 1 段'}
    check = {'op': 'text', 'selector': '#result', 'expected': '订单明细', 'actual': '系统首页', 'passed': False}
    report = {'category': 'product', 'screenshot': 2, 'case_ids': ['TC-01'], 'requirements': [requirement], 'check': check}
    row = {'id': 'TC-01', 'status': 'failed', 'checks': [check.copy()], 'requirement_ids': ['R1'],
           'steps': [{'op': 'open', 'status': 'done'}, {'op': 'click', 'selector': '#button', 'status': 'done'}],
           'screenshots': [1, 2]}
    plan = {'steps': [{'op': 'click', 'selector': '#button'}], 'assertions': [check.copy()], 'source': {'requirement_ids': ['R1']}}
    return {'results': [row], 'selected': ['TC-01'], 'diagnostics': [report], '_oracle_verified': True,
            '_plan': {'TC-01': plan}, '_requirements': {'R1': requirement.copy()}, '_screenshots': {1: 'first', 2: 'final'}}


@pytest.mark.parametrize('mutation', ['no_assertion', 'passing_case', 'different_assertion', 'unrelated_requirement',
                                      'unverified_screenshot', 'wrong_screenshot', 'network_block'])
def test_named_defect_without_matching_evidence_has_no_credit(mutation):
    run = defect_run()
    assert verified_defect_cases(run) == {'TC-01'}
    row, report = run['results'][0], run['diagnostics'][0]
    if mutation == 'no_assertion':
        row['checks'] = []
    elif mutation == 'passing_case':
        row['status'] = 'passed'
    elif mutation == 'different_assertion':
        report['check']['actual'] = '另一个页面'
    elif mutation == 'unrelated_requirement':
        row['requirement_ids'] = ['R2']
    elif mutation == 'unverified_screenshot':
        run['_screenshots'].pop(2)
    elif mutation == 'wrong_screenshot':
        report['screenshot'] = 9
    else:
        row['network_block'] = {'reason': '请求已被拦截'}
    oracle = {'TC-01': {'defect': 'known'}}
    sample = {'stage': 'diagnosis', 'rule': 'product', 'fragments': []}
    assert grade(sample, {}, {}, run, oracle)[1] == {'facts': False, 'citations': False}
    assert software_metrics(run, run, None, {'R1'}, oracle)['detected']['passed'] == 0


def design_detail():
    quote = '输入数量 3 后显示“审核通过”。'
    evidence = {'requirements': [{'id': 'R1', 'title': '提交数量', 'rule': quote, 'source_id': 'S1', 'quote': quote}],
                'sources': [{'id': 'S1', 'name': '需求', 'locator': '第 1 段', 'content': quote}], 'ambiguities': [],
                'observation': {'status': 200, 'url': 'https://example.com/orders', 'elements': [
                    {'id': 'E1', 'role': 'number', 'label': '数量', 'locator': '#quantity'},
                    {'id': 'E2', 'role': 'p', 'label': '审核结果', 'locator': '#result'},
                ]}}
    case = {'id': 'TC-01', 'requirement_ids': ['R1'], 'module': '订单', 'title': '读取审核结果',
            'priority': 'P1', 'type': 'normal', 'preconditions': '', 'data': '数量=3', 'expected': '显示“审核通过”',
            'expected_basis': 'requirement', 'steps': [{'action': 'enter', 'detail': '输入 3', 'element_id': 'E1'}],
            'assertions': [{'kind': 'text', 'detail': '显示“审核通过”', 'element_id': 'E2'}]}
    return {'evidence': evidence, 'revision': {'design': {'cases': [case]}}}


@pytest.mark.parametrize('mutation', ['wrong_input', 'omitted_step', 'wrong_locator', 'wrong_requirement', 'assertion_text_only'])
def test_expected_prose_cannot_substitute_for_design_evidence(mutation):
    sample = {'stage': 'cases', 'rule': 'expected', 'fragments': ['审核通过']}
    detail = design_detail()
    assert grade(sample, detail, {}, {}, {})[1] == {'coverage': True, 'assertions': True}
    case = detail['revision']['design']['cases'][0]
    if mutation == 'wrong_input':
        case['steps'][0]['detail'] = '输入 4'
    elif mutation == 'omitted_step':
        case['steps'] = [{'action': 'inspect', 'detail': '审核通过'}]
    elif mutation == 'wrong_locator':
        case['assertions'][0]['element_id'] = 'E99'
    elif mutation == 'wrong_requirement':
        case['requirement_ids'] = ['R2']
    else:
        case['assertions'][0]['detail'] = '显示“其他结果”'
    assert grade(sample, detail, {}, {}, {})[1] == {'coverage': False, 'assertions': False}


def test_agent_metrics_keep_refusals_and_unassessed_out_of_completion_and_quality():
    rows = [
        {'quality': 'passed', 'completed_task': True, 'checks': {}},
        {'quality': 'passed', 'classification': 'expected_refusal', 'completed_task': False, 'checks': {'binding': True}},
        {'quality': 'failed', 'classification': 'agent_blocked', 'completed_task': False, 'checks': {'binding': False}},
        {'quality': 'unassessed', 'completed_task': True, 'checks': {}},
    ]
    metrics = agent_metrics(rows, 5, 2)
    for name, expected in {'quality': (2, 3), 'completion': (2, 5), 'judged': (3, 5),
                           'unassessed': (2, 5), 'expected_refusal': (1, 2)}.items():
        assert (metrics[name]['passed'], metrics[name]['total']) == expected
