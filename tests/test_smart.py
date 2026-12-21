import asyncio
import json
from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

import httpx
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import SecretStr

from agentflow.agents import smart
from agentflow.agents.office_files import write_workbook
from agentflow.agents.retrieval import ResearchAgent
from agentflow.research_schema import ActionItem, Conclusion, Finding, Plan, ReportDraft, Source, Verification
from agentflow.service import create_app
from agentflow.settings import Settings


def office_model(_settings, _role, schema, _instructions, _payload, _redact):
    if schema is Plan:
        return Plan(objective='整理会议纪要', steps=['核验会议原文', '生成交付文件'], research='none',
                    deliverables=['docx', 'xlsx'])
    if schema is Verification:
        return Verification(status='verified', summary='已按会议原文核实',
                            conclusions=[Conclusion(text='周五发布', excerpt='决定周五发布')],
                            actions=[ActionItem(item='准备发布材料', owner='林悦', deadline='周四', excerpt='林悦周四准备发布材料')])
    return ReportDraft(title='发布会议纪要', overview='会议明确了发布日期和准备工作。')


def test_office_graph_download_and_persistence(tmp_path, monkeypatch):
    async def structured(*args):
        return office_model(*args)

    async def unexpected_network(*args):
        raise AssertionError('Office workflow entered browser')

    monkeypatch.setattr(smart, 'structured', structured)
    monkeypatch.setattr(smart, 'execute_browser', unexpected_network)
    settings = Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key=SecretStr(''))
    base_url = 'http://127.0.0.1'
    with TestClient(create_app(settings), base_url=base_url) as client:
        task = client.post('/api/tasks', json={'mode': 'smart', 'prompt': '决定周五发布。林悦周四准备发布材料。'}).json()
        route = f'/api/tasks/{task["id"]}'
        events = client.get(f'{route}/events').text.splitlines()
        logs = [json.loads(line.removeprefix('data: ')) for line in events if line.startswith('data: ')]
        assert logs[-1]['data']['status'] == 'succeeded'
        assert [entry['data']['agent'] for entry in logs if entry['type'] == 'agent' and entry['data']['status'] == 'skipped'] == ['research', 'browser']
        detail = client.get(route).json()
        assert detail['plan']['research'] == 'none'
        assert detail['verification']['actions'][0]['owner'] == '林悦'
        assert len(detail['files']) == 2

    with TestClient(create_app(settings), base_url=base_url) as client:
        for item in detail['files']:
            response = client.get(f'{route}/files/{item["id"]}')
            assert response.status_code == 200
            assert response.headers['content-disposition'].startswith('attachment;')
            assert len(response.content) == item['size']
            assert client.get(f'/api/tasks/{uuid4()}/files/{item["id"]}').status_code == 404
            if item['format'] == 'docx':
                assert '准备发布材料' in '\n'.join(p.text for p in Document(BytesIO(response.content)).paragraphs)
            else:
                assert load_workbook(BytesIO(response.content)).worksheets[0]['B2'].value == '林悦'
        assert client.get(f'{route}/files/%2E%2E%2F.env').status_code in (404, 422)
        assert client.get(f'{route}/files/{uuid4()}').status_code == 404


def test_verification_uses_known_sources_and_flags_missing_fields():
    source = Source(id='github:team/project', kind='github', title='team/project', url='https://github.com/team/project',
                    summary='Graph workflow library', queried_at=datetime.now(UTC), stars=17)
    conclusions = Verification(status='verified', summary='核验结果', findings=[
        Finding(source_id=source.id, status='verified', core='图编排', scenario='任务流程'),
        Finding(source_id='made-up', status='verified', core='不存在', scenario='不存在'),
    ])
    result = smart.ground_verification(conclusions, Plan(objective='对比框架', steps=['检索'], research='github', target_count=1), [source], '')
    assert result.status == 'partial'
    assert len(result.findings) == 1
    assert result.findings[0].status == 'partial'
    assert '许可证' in result.issues[0]


def test_report_recovers_omitted_format_but_flags_missing_actions(tmp_path, monkeypatch):
    async def structured(*args):
        result = office_model(*args)
        if isinstance(result, Plan):
            return result.model_copy(update={'deliverables': ['docx']})
        return result

    monkeypatch.setattr(smart, 'structured', structured)
    settings = Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key=SecretStr(''))
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={'mode': 'smart', 'prompt': (
            '决定周五发布。林悦周四准备发布材料。请生成 Word 纪要和 Excel 行动清单，列出两项待办。'
        )}).json()
        route = f'/api/tasks/{task["id"]}'
        assert client.get(route + '/events').status_code == 200
        saved = client.get(route).json()
        assert saved['status'] == 'partial' and saved['verification']['status'] == 'partial'
        assert {item['format'] for item in saved['files']} == {'docx', 'xlsx'}


def test_excel_values_are_literal_and_star_counts_are_numeric():
    plan = Plan(objective='对比框架', steps=['检索'], research='github')
    source = Source(id='repo', kind='github', title='test/repo', url='https://github.com/test/repo', summary='资料',
                    queried_at=datetime.now(UTC), stars=123, license='MIT')
    check = Verification(status='verified', summary='结果', findings=[
        Finding(source_id='repo', status='verified', core='=1+1', scenario='项目')])
    data = write_workbook(ReportDraft(title='框架对比', overview='概要'), plan, [source], check)
    sheet = load_workbook(BytesIO(data)).worksheets[0]
    assert sheet['B2'].value == 123 and sheet['B2'].data_type == 'n'
    assert sheet['D2'].value == '=1+1' and sheet['D2'].data_type == 's'


def test_github_rate_limit_uses_exact_official_search_and_public_readme(monkeypatch):
    calls = []

    def respond(request):
        calls.append((request.url.host, request.url.path))
        if request.url.path == '/repos/example/framework':
            return httpx.Response(403, headers={'X-RateLimit-Remaining': '0'})
        if request.url.path == '/search/repositories':
            assert request.url.params['q'] == 'repo:example/framework'
            return httpx.Response(200, json={'items': [{
                'full_name': 'example/framework', 'html_url': 'https://github.com/example/framework',
                'default_branch': 'main', 'private': False, 'stargazers_count': 7, 'license': {'spdx_id': 'MIT'},
            }]})
        assert request.url.host == 'raw.githubusercontent.com' and 'authorization' not in request.headers
        return httpx.Response(200, text='# Workflow framework\nPublic README evidence')

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    settings = Settings(_env_file=None, github_api_token=SecretStr('unit-test-token'))
    plan = Plan(objective='仓库对比', steps=['检索'], research='github', repositories=['example/framework'], target_count=1)
    sources = asyncio.run(ResearchAgent(settings, ['github.com'], str).run(plan, [], '', [], lambda *args, **kw: None))
    assert len(sources) == 1 and sources[0].stars == 7 and sources[0].license == 'MIT'
    assert 'search/repositories' in sources[0].api_url and 'Public README evidence' in sources[0].summary
    assert calls == [('api.github.com', '/repos/example/framework'), ('api.github.com', '/search/repositories'),
                     ('raw.githubusercontent.com', '/example/framework/main/README.md')]
