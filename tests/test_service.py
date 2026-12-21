import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from pydantic import SecretStr

from agentflow.agents import chatbot
from agentflow.agents.browser import allowed_domains, get_browser_model
from agentflow.core.llm import TaskError
from agentflow.service import create_app
from agentflow.settings import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key=SecretStr(''), compatible_api_key=SecretStr(''))


def client_for(settings):
    return TestClient(create_app(settings), base_url='http://127.0.0.1')


def parse_events(response):
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def test_health_and_unconfigured_model(settings):
    with client_for(settings) as client:
        assert client.get('/api/health').json()['status'] == 'ok'
        assert not client.get('/api/models').json()['chat']['configured']
        assert client.post('/api/models/test').status_code == 400
        assert client.post('/api/models/test?mode=browser').status_code == 400
        assert client.post('/api/tasks', json={'prompt': '  '}).status_code == 422


@pytest.mark.parametrize('mode', ['chat', 'browser'])
def test_missing_key_graph_and_replay(settings, mode):
    with client_for(settings) as client:
        created = client.post('/api/tasks', json={'prompt': '测试任务', 'mode': mode})
        assert created.status_code == 202
        task = created.json()
        UUID(task['id'])
        url = '/api/tasks/' + task['id']
        events = parse_events(client.get(url + '/events'))
        assert [event['data']['stage'] for event in events if event['type'] == 'step'] == ['plan', 'route', 'execute']
        assert [event['data']['status'] for event in events if event['type'] == 'status'] == ['queued', 'running', 'failed']
        assert 'DEEPSEEK_API_KEY' in events[-1]['data']['error']
        resumed = parse_events(client.get(url + '/events', headers={'Last-Event-ID': str(events[-2]['id'])}))
        assert resumed == events[-1:]
        assert client.get(url + '/screenshots/1').status_code == 404

    with client_for(settings) as restarted:
        assert restarted.get(url).json()['status'] == 'failed'
        assert restarted.get('/api/tasks').json()[0]['id'] == task['id']


def test_successful_chat_graph_with_test_double(settings, monkeypatch):
    # The fake provider is confined to this regression test. The live task never uses it.
    monkeypatch.setattr(chatbot, 'get_model', lambda _profile: FakeListChatModel(responses=['流程结果']))
    with client_for(settings) as client:
        task = client.post('/api/tasks', json={'prompt': '测试成功分支', 'mode': 'chat'}).json()
        url = '/api/tasks/' + task['id']
        events = parse_events(client.get(url + '/events'))
        assert events[-1]['data']['status'] == 'succeeded'
        assert events[-1]['data']['result'] == '流程结果'
        assert any(event['type'] == 'token' for event in events)
        assert client.get(url).json()['result'] == '流程结果'


def test_browser_limit_before_network(settings):
    import asyncio

    with pytest.raises(TaskError, match='公开域名'):
        asyncio.run(allowed_domains('打开 https://localhost/', settings.browser_allowed_domains))
    with pytest.raises(TaskError, match='公开网页'):
        asyncio.run(allowed_domains('打开网页并执行支付', settings.browser_allowed_domains))


def test_browser_adapter_configuration(settings):
    candidate = settings.model_copy(update={'deepseek_api_key': SecretStr('test-only')})
    browser_model = get_browser_model(candidate)
    assert browser_model.provider == 'deepseek'
    assert browser_model.name == settings.deepseek_model
    assert browser_model._request_kwargs()['extra_body'] == {'thinking': {'type': 'disabled'}}

    candidate = settings.model_copy(update={
        'browser_llm_provider': 'openai-compatible', 'compatible_api_key': SecretStr('test-only'),
    })
    assert get_browser_model(candidate).name == settings.compatible_model
