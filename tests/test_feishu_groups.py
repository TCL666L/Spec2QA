import asyncio
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import SecretStr

from agentflow.agents import smart
from agentflow.integrations.feishu import groups
from agentflow.integrations.feishu.gateway import Message
from agentflow.integrations.feishu.transport import FeishuHistoryError, FeishuTransport
from agentflow.runner import TaskRunner
from agentflow.research_schema import Plan
from agentflow.service import create_app
from agentflow.settings import Settings
from scripts.feishu_group_pair import matches_group_challenge, write_chat

CHAT = 'oc_test_group'
USER = 'ou_test_group_actor'
QUOTE = '测试员甲负责在周五核对登录边界。'
RULE = '密码长度为 6 到 12 字符，含端点。'
GROUP_PATH = '/api/integrations/feishu/groups'


def item(ref, chat=CHAT, text=QUOTE, minutes=2, sender='user'):
    sent = datetime.now(UTC) - timedelta(minutes=minutes)
    return SimpleNamespace(message_id=ref, chat_id=chat, msg_type='text', deleted=False,
                           sender=SimpleNamespace(sender_type=sender), create_time=str(int(sent.timestamp() * 1000)),
                           body=SimpleNamespace(content=json.dumps({'text': text})))


class FixtureTransport:
    def __init__(self):
        self.reads, self.texts, self.files = [], [], []
        self.bad_history = None
        self.group_first = item('om_fixture_first')

    async def history_page(self, chat, start, end, cursor):
        self.reads.append((chat, start, end, cursor))
        if self.bad_history:
            raise FeishuHistoryError(self.bad_history)
        if not cursor:
            return [self.group_first, item('om_fixture_wrong', 'oc_other_group'), item('om_fixture_old', minutes=60000),
                    item('om_fixture_bot', sender='bot')], True, 'next'
        return [self.group_first, item('om_fixture_rule', text=RULE)], False, None

    async def send_text(self, chat, message, action, body):
        self.texts.append((chat, message, action))

    async def send_file(self, chat, message, name, body, **_kwargs):
        self.files.append((chat, message, name, body))

    async def close(self):
        pass


def configure(client):
    gateway = client.app.state.feishu
    gateway.users, gateway.chats = {USER}, {CHAT}
    gateway.state, gateway.transport = 'connected', FixtureTransport()
    return gateway, gateway.key(CHAT)


@pytest.fixture
def client_settings(tmp_path):
    return Settings(_env_file=None, data_dir=tmp_path)


def await_collect(client, task_id):
    response = client.get(f'/api/tasks/{task_id}/events')
    assert response.is_success
    return client.get(f'{GROUP_PATH}/tasks/{task_id}').json()


def test_group_gate_collection_grounding_download_and_restart(client_settings, monkeypatch):
    async def draft(*args):
        payload = args[4]
        assert {row['text'] for row in payload['messages']} == {QUOTE, RULE}
        source = {row['text']: row['id'] for row in payload['messages']}
        return groups.Draft(items=[
            groups.Finding(category='todo', message=source[QUOTE], quote=QUOTE, owner='测试员甲', deadline='明天'),
            groups.Finding(category='requirement', message=source[RULE], quote=RULE),
            groups.Finding(category='bug', message=source[RULE], quote='不存在的反馈'),
        ])

    monkeypatch.setattr(groups, 'structured', draft)
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, key = configure(client)
        for group in (key, '0' * 64):
            response = client.post(f'{GROUP_PATH}/tasks', json={'group': group})
            assert response.status_code == 400
        assert not gateway.transport.reads
        message = Message('om_fixture_command', CHAT, USER, 'group', '整理今天群消息', mentioned_bot=True)
        other = Message('om_fixture_rejected', 'oc_other_group', USER, 'group', message.text, mentioned_bot=True)
        client.portal.call(gateway.process, other)
        assert not gateway.transport.reads
        client.portal.call(gateway.process, message)
        client.portal.call(gateway.process, message)
        rows = client.get(GROUP_PATH).json()
        assert rows['groups'][0]['verified']
        assert len(rows['history']) == 1 and gateway.counters['duplicate'] == 1
        task_id = rows['history'][0]['task_id']
        detail = await_collect(client, task_id)
        assert detail['task']['status'] == 'partial' and detail['pages'] == 2 and len(detail['messages']) == 2
        assert detail['dropped_items'] == 1
        assert detail['task']['platform_delivery']['state'] == 'sent'
        assert detail['items'][0]['owner'] == '测试员甲' and not detail['items'][0]['deadline']
        assert CHAT not in json.dumps(detail) and 'om_fixture' not in json.dumps(detail)
        assert len(gateway.transport.files) == 2
        word, excel = [row for row in detail['task']['files'] if row['format'] == 'docx'][0], [row for row in detail['task']['files'] if row['format'] == 'xlsx'][0]
        for file, parser in ((word, Document), (excel, load_workbook)):
            found = client.get(f'/api/tasks/{task_id}/files/{file["id"]}')
            assert found.is_success
            loaded = parser(BytesIO(found.content))
            if file == word:
                assert any(QUOTE in paragraph.text for paragraph in loaded.paragraphs)
            else:
                assert loaded['待办清单']['F2'].value == '未明确'
                loaded.close()
        assert not client.get('/api/tasks').json()[0]['mode'] == 'qa'
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, key = configure(client)
        assert client.get(GROUP_PATH).json()['groups'][0]['verified']
        assert client.get(f'{GROUP_PATH}/tasks/{task_id}').json()['items'] == detail['items']
        gateway.chats.clear()
        assert client.get(f'{GROUP_PATH}/tasks/{task_id}').status_code == 400


@pytest.mark.parametrize('failure', ['飞书历史接口返回错误（99991672）。请检查 im:message.group_msg。', '飞书历史接口连接失败或超时，请检查网络。'])
def test_history_failure_persists_without_fabricated_evidence(client_settings, failure):
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, key = configure(client)
        gateway.transport.bad_history = failure
        client.portal.call(gateway.groups.verify_chat, Message('om_fixture_verify', CHAT, USER, 'group', '验证', mentioned_bot=True))
        response = client.post(f'{GROUP_PATH}/tasks', json={'group': key})
        assert response.status_code == 202
        detail = await_collect(client, response.json()['id'])
        assert detail['task']['status'] == 'failed' and detail['task']['error'] == failure
        assert detail['task']['platform_delivery']['state'] == 'local'
        assert not detail['messages'] and not detail['items'] and not detail['task']['files']


def test_only_confirmed_grounded_items_enter_qa_without_starting_an_execution(client_settings, monkeypatch):
    async def draft(*args):
        ref = next(row['id'] for row in args[4]['messages'] if row['text'] == RULE)
        return groups.Draft(items=[groups.Finding(category='requirement', message=ref, quote=RULE)])

    async def no_external_model(self, task):
        return 'fixture', 'succeeded'

    monkeypatch.setattr(groups, 'structured', draft)
    monkeypatch.setattr(TaskRunner, 'stream_graph', no_external_model)
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, key = configure(client)
        client.portal.call(gateway.groups.verify_chat, Message('om_fixture_verify', CHAT, USER, 'group', '验证', mentioned_bot=True))
        task_id = client.post(f'{GROUP_PATH}/tasks', json={'group': key, 'period': '7d'}).json()['id']
        await_collect(client, task_id)
        endpoint = f'{GROUP_PATH}/tasks/{task_id}/qa'
        base = {'target': 'http://127.0.0.1:8765/login', 'confirmed': True, 'authorized': True, 'item_ids': [1]}
        assert client.post(endpoint, json={**base, 'confirmed': False}).status_code == 422
        assert client.post(endpoint, json={**base, 'item_ids': [99]}).status_code == 400
        task = client.post(endpoint, json=base)
        assert task.status_code == 202 and RULE in task.json()['prompt']
        qa_id = task.json()['id']
        assert client.get(f'/api/qa/{qa_id}/runs').json() == []
        assert client.get(f'{GROUP_PATH}/tasks/{task_id}').json()['qa_id'] == qa_id
        assert client.post(endpoint, json=base).status_code == 400
        assert client.post(f'{GROUP_PATH}/tasks/{task_id}/runs/{uuid4()}/deliver').status_code == 400


def test_sdk_history_uses_seconds_cursor_and_denies_other_chat(monkeypatch):
    settings = Settings(_env_file=None, feishu_app_id=SecretStr('cli_test_group'), feishu_app_secret=SecretStr('test-group-secret'))
    transport = FeishuTransport(settings, {USER}, {CHAT})
    calls = []

    async def fetch(query):
        calls.append(query)
        return SimpleNamespace(success=lambda: True, data=SimpleNamespace(items=[], has_more=False, page_token=None))

    monkeypatch.setattr(transport.channel.client.im.v1.message, 'alist', fetch)
    end = datetime.now(UTC)
    start = end - timedelta(hours=24)
    asyncio.run(transport.history_page(CHAT, start, end, 'next'))
    assert len(calls) == 1
    assert calls[0].container_id_type == 'chat' and calls[0].start_time == str(int(start.timestamp()))
    assert calls[0].end_time == str(int(end.timestamp()) + 1) and calls[0].page_token == 'next'
    with pytest.raises(FeishuHistoryError, match='未获授权'):
        asyncio.run(transport.history_page('oc_other_group', start, end))
    assert len(calls) == 1


def test_assignee_and_deadline_require_explicit_assignment():
    text = '测试员甲反馈周五看到了异常，负责人：测试员乙；截止时间：下周二。'
    messages = [{'id': 'M001', 'sent_at': '2026-12-21T00:00:00+00:00', 'text': text}]
    draft = groups.Draft(items=[
        groups.Finding(category='todo', message='M001', quote=text, owner='测试员甲', deadline='周五'),
        groups.Finding(category='todo', message='M001', quote='负责人：测试员乙；截止时间：下周二。', owner='测试员乙', deadline='下周二'),
    ])
    invalid, valid = groups.verify_findings(draft.items, messages)
    assert not invalid['owner'] and not invalid['deadline']
    assert (valid['owner'], valid['deadline']) == ('测试员乙', '下周二')


def test_explicit_prefixes_recover_verbatim_entries_from_rejected_model_quotes():
    text = (
        '- 产品需求：优惠券在结算页只可使用一次。\n'
        '【缺陷反馈】订单已取消时仍展示付款按钮。\n'
        '待办事项：负责人：演示成员甲；截止时间：周四；核对退款提示。\n'
        '测试进度：已完成库存回归。\n'
        '我们可以讨论测试进度：还没统计。'
    )
    messages = [{'id': 'M008', 'sent_at': '2026-12-21T00:00:00+00:00', 'text': text}]
    draft = groups.Draft(items=[
        groups.Finding(category='requirement', message='M008', quote='每个优惠券只允许使用一次。'),
        groups.Finding(category='todo', message='M009', quote='核对退款提示。'),
        groups.Finding(category='progress', message='M008', quote='已完成库存回归。'),
    ])
    items, counts = groups.extract_evidence(draft, messages)
    assert [item['category'] for item in items] == ['requirement', 'bug', 'todo', 'progress']
    assert all(item['quote'] in text and item['message'] == 'M008' for item in items)
    assert (items[2]['owner'], items[2]['deadline']) == ('演示成员甲', '周四')
    assert counts == {'model_candidates': 3, 'model_grounded': 1, 'rule_grounded': 4, 'model_rejected': 2}


@pytest.mark.parametrize('explicit', [True, False])
def test_model_failure_delivers_only_grounded_files(client_settings, monkeypatch, explicit):
    async def failed(*_args):
        raise TimeoutError

    monkeypatch.setattr(groups, 'structured', failed)
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, key = configure(client)
        gateway.transport.group_first = item('om_fixture_first', text='待办：核对退款提示。' if explicit else '收到，谢谢。')
        client.portal.call(gateway.groups.verify_chat, Message('om_fixture_verify', CHAT, USER, 'group', '验证', mentioned_bot=True))
        response = client.post(f'{GROUP_PATH}/tasks', json={'group': key, 'send_to_group': True})
        detail = await_collect(client, response.json()['id'])
        assert detail['task']['status'] == 'partial' and detail['extraction_error']
        assert len(detail['items']) == int(explicit)
        assert len(gateway.transport.files) == (2 if explicit else 0)


def test_pair_requires_named_bot_and_current_allowlisted_actor(tmp_path):
    challenge = 'Spec2QA 群配对 local-fixture'
    message = SimpleNamespace(chat_id=CHAT, chat_type='group', mentioned_bot=True,
                              sender=SimpleNamespace(open_id=USER, is_bot=False),
                              content=SimpleNamespace(kind='text', text='@_user_1 ' + challenge),
                              mentions=[SimpleNamespace(key='@_user_1', name='机器人', is_bot=True)])
    assert matches_group_challenge(message, {USER}, challenge)
    message.mentioned_bot = False
    assert matches_group_challenge(message, {USER}, challenge)
    assert not matches_group_challenge(message, set(), challenge)
    assert not matches_group_challenge(message, {USER}, challenge + 'X')
    message.mentions[0].is_bot = False
    assert not matches_group_challenge(message, {USER}, challenge)
    message.mentions[0].open_id = 'ou_example_bot'
    assert matches_group_challenge(message, {USER}, challenge, SimpleNamespace(open_id='ou_example_bot'))
    path = tmp_path / '.env'
    path.write_bytes(b'\xef\xbb\xbfFEISHU_APP_SECRET=leave_unmodified\r\nFEISHU_ALLOWED_CHAT_IDS=\r\n')
    write_chat(path, CHAT)
    write_chat(path, CHAT)
    assert path.read_bytes() == (
        b'\xef\xbb\xbfFEISHU_APP_SECRET=leave_unmodified\r\nFEISHU_ALLOWED_CHAT_IDS=oc_test_group\r\n'
    )


def test_group_office_cannot_follow_a_model_plan_for_online_research(client_settings, monkeypatch):
    async def propose(*_args):
        return Plan(objective='公开网站调研', steps=['访问网页'], research='web', browse=True)

    monkeypatch.setattr(smart, 'structured', propose)
    with TestClient(create_app(client_settings), base_url='http://127.0.0.1') as client:
        gateway, _ = configure(client)
        message = Message('om_fixture_office', CHAT, USER, 'group', '/办公 请访问网页', mentioned_bot=True)
        client.portal.call(gateway.process, message)
        task = client.get('/api/integrations').json()['recent'][0]
        result = client.get('/api/tasks/' + task['id']).json()
        assert result['status'] == 'failed' and '只能整理现有资料' in result['error']
        stream = client.get(f"/api/tasks/{task['id']}/events")
        assert all(json.loads(line[6:])['type'] not in {'browser', 'screenshot'} for line in stream.text.splitlines()
                   if line.startswith('data: '))
