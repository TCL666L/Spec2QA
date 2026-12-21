import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agentflow.agents.knowledge_agent import EvidenceReview, apply_evidence_review, validate_knowledge
from agentflow.agents.requirements import explicit_deliverables, verify_office_fields
from agentflow.evaluation import DATASET, SampleResult, metrics
from agentflow.evaluation_rules import Check, Sample, matches, probe_claim
from agentflow.rag_schema import CitedClaim, EvidenceQuote
from agentflow.research_schema import ActionItem, Source, Verification
from agentflow.service import create_app
from agentflow.settings import Settings


DATA = [Sample.model_validate(row) for row in json.loads(DATASET.read_text(encoding='utf-8'))['samples']]
PROBES = [sample for sample in DATA if sample.kind == 'claim']


@pytest.mark.parametrize('sample', PROBES, ids=lambda sample: sample.id)
def test_frozen_citation_probe(sample):
    _, checks = probe_claim(sample)
    assert checks[0].passed


@pytest.mark.parametrize(('quote', 'claim', 'expected'), [
    ('单车维修额度不得超过180元/次。', '单车维修每次最高180元。', True),
    ('承包人员不享有每月8小时培训。', '承包人员享有每月8小时培训。', False),
    ('报名应在会前3个工作日完成。', '报名应在会前3天完成。', False),
    ('上限：92；单位：元/人/晚；条件：须附发票', '每人每晚92元，须附发票。', True),
    ('报名应在会前3个工作日完成。', '报名应在会前3个工作日完成。', True),
])
def test_independent_unit_and_polarity_cases(quote, claim, expected):
    source = Source(id='K1', title='虚构制度', summary=quote, url='', kind='knowledge', queried_at=datetime.now(UTC))
    candidate = CitedClaim(text=claim, citations=[EvidenceQuote(source_id='K1', quote=quote)])
    result = validate_knowledge(Verification(status='verified', summary='测试', claims=[candidate]), [source])
    assert bool(result.claims) is expected


def test_evaluation_metrics_exclude_unassessed_and_track_applicability():
    sample = PROBES[0]
    results = [SampleResult(sample=sample, elapsed_ms=1, quality='unassessed', reason='评委超时'),
               SampleResult(sample=sample, elapsed_ms=1, quality='passed',
                            checks=[Check(metric='citations', label='独立引用检查', passed=True)])]
    values = metrics(results)
    assert values['quality'] == {'passed': 1, 'total': 1, 'value': 1.0}
    assert values['unassessed'] == 1 and values['execution']['value'] is None and values['refusal']['total'] == 0


def test_amount_and_deadline_rules_match_complete_numeric_tokens():
    assert matches(['80', r'7\s*个?工作日'], '报销上限80元，期限为7个工作日。')
    assert not matches(['80'], '报销上限480元。')
    assert not matches(['80'], '报销上限1,080元。')
    assert not matches([r'7\s*个?工作日'], '期限为17个工作日。')


def test_semantic_uncertainty_and_missing_request_prevent_full_success():
    claim = CitedClaim(text='提交前需经理审核。', citations=[EvidenceQuote(source_id='K1', quote='提交前需经理审核。')])
    check = Verification(status='verified', summary='候选', claims=[claim])
    assert apply_evidence_review(check, None).status == 'unverified'
    assert not apply_evidence_review(check, EvidenceReview(supported_claims=[2], complete=True)).claims
    revised = apply_evidence_review(check, EvidenceReview(supported_claims=[1], complete=False, missing=['未核实提交时限。']))
    assert revised.status == 'partial' and revised.claims == [claim] and revised.issues == ['未核实提交时限。']


def test_explicit_file_formats_and_missing_action_fields():
    assert explicit_deliverables('生成Word 指南和 Excel 对比表') == ['docx', 'xlsx']
    assert explicit_deliverables('生成 Word 文件，无需生成 Excel 文件') == ['docx']
    assert explicit_deliverables('Word 和 Excel 区别是什么？') == []
    initial = Verification(status='verified', summary='模型判定完整', actions=[
        ActionItem(item='准备材料', owner='陈阳', deadline='未指定', excerpt='陈阳准备材料'),
    ])
    check = verify_office_fields(initial, '输出 Excel 行动清单，列出两项待办、负责人和期限。')
    assert check.status == 'partial' and len(check.issues) == 2


def test_single_evaluation_sse_and_persistence(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        assert len(client.get('/api/evaluation/dataset').json()['samples']) >= 20
        assert client.post('/api/evaluation/runs', json={'sample_ids': ['unknown']}).status_code == 400
        created = client.post('/api/evaluation/runs', json={'sample_ids': ['claim-valid-unit']})
        assert created.status_code == 202
        route = '/api/evaluation/runs/' + created.json()['id']
        response = client.get(route + '/events')
        assert response.headers['content-type'].startswith('text/event-stream')
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['status'] == 'completed' and events[-1]['completed'] == 1
        before = client.get(route).json()
        assert before['results'][0]['quality'] == 'passed'
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        assert client.get(route).json() == before
        assert client.get('/api/evaluation/runs').json()[0]['completed'] == 1
