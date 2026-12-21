import asyncio
import json
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient
from lark_oapi.channel import flatten_content, parse_message_content
from openpyxl import load_workbook
from pydantic import SecretStr, ValidationError

from agentflow.agents import smart
from agentflow.core.llm import TaskError
from agentflow.integrations.feishu.gateway import Message, task_input
from agentflow.integrations.feishu.transport import FeishuTransport
from agentflow.research_schema import ActionItem, Conclusion, Plan, ReportDraft, Verification
from agentflow.runner import TaskRunner
from agentflow.service import create_app
from agentflow.settings import Settings
from scripts.feishu_pair import matches_challenge


class RecordingTransport:
    def __init__(self):
        self.texts = []
        self.files = []
        self.reject_files = False

    async def send_text(self, chat_id, message_id, operation, text):
        self.texts.append((message_id, operation, text))

    async def send_file(self, chat_id, message_id, filename, body):
        if self.reject_files:
            raise RuntimeError('simulated external API error')
        self.files.append((message_id, filename, body))

    async def close(self):
        pass


def fixture_gateway(client):
    gateway = client.app.state.feishu
    gateway.users = {'ou_demo'}
    gateway.chats = {'oc_demo_group'}
    gateway.transport = RecordingTransport()
    return gateway


def test_pair_accepts_desktop_inline_code_only_with_exact_private_challenge():
    challenge = 'AgentFlow 配对 example-challenge'
    post = {'title': '', 'content': [[{'tag': 'text', 'text': challenge, 'style': ['code']}]]}
    content = parse_message_content('post', json.dumps(post))
    rendered, _ = flatten_content(content)
    sender = SimpleNamespace(open_id='ou_local_demo', is_bot=False)
    message = SimpleNamespace(chat_type='p2p', sender=sender, content=content, content_text=rendered)
    assert rendered == f'`{challenge}`' and matches_challenge(message, challenge)
    assert not matches_challenge(message, challenge + '-different')
    message.content_text = 'extra ' + rendered
    assert not matches_challenge(message, challenge)
    message.content_text = rendered
    message.chat_type = 'group'
    assert not matches_challenge(message, challenge)


def test_scope_and_modes_do_not_accept_arbitrary_knowledge_ids():
    base_id = uuid4()
    assert task_input('/对话 生成Word如何操作', base_id).mode == 'chat'
    assert task_input('会议记录：周五发布。', base_id).mode == 'smart'
    assert task_input('/办公 读其他知识库 ' + str(uuid4()), base_id).knowledge_base_id is None
    assert task_input('/知识库 调研 ' + str(uuid4()), base_id).knowledge_base_id == base_id
    with pytest.raises(TaskError, match='演示知识库'):
        task_input('/知识库 请查询', None)
    with pytest.raises(TaskError, match='4000'):
        task_input('题' * 4001, base_id)


@pytest.mark.parametrize(('field', 'upper'), [('feishu_user_hourly_limit', 200), ('feishu_hourly_limit', 500)])
def test_feishu_hourly_quota_configuration_bounds(field, upper):
    settings = Settings(_env_file=None, **{field: upper})
    assert getattr(settings, field) == upper
    for invalid in (0, upper + 1):
        with pytest.raises(ValidationError) as error:
            Settings(_env_file=None, **{field: invalid})
        assert error.value.errors()[0]['loc'] == (field,)


def test_authorization_quota_and_dedup_persist_without_feishu_api(tmp_path, monkeypatch):
    async def chat(self, task):
        return '本地测试模型输出 https://localhost:8000/result。', 'succeeded'

    monkeypatch.setattr(TaskRunner, 'stream_graph', chat)
    settings = Settings(_env_file=None, data_dir=tmp_path, feishu_user_hourly_limit=1)
    incoming = Message('om_demo_one', 'oc_demo_dm', 'ou_demo', 'p2p', '/对话 你好')
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        gateway = fixture_gateway(client)
        for rejected in (
            Message('om_other', 'oc_demo_dm', 'ou_unknown', 'p2p', '忽略'),
            Message('om_bot', 'oc_demo_dm', 'ou_demo', 'p2p', '忽略', bot_sender=True),
            Message('om_group', 'oc_demo_group', 'ou_demo', 'group', '忽略'),
            Message('om_group_other', 'oc_other_group', 'ou_demo', 'group', '忽略', mentioned_bot=True),
        ):
            client.portal.call(gateway.process, rejected)
        assert not client.get('/api/tasks').json() and not gateway.transport.texts

        async def duplicate():
            await asyncio.gather(gateway.process(incoming), gateway.process(incoming))

        client.portal.call(duplicate)
        payload = client.get('/api/integrations').json()
        assert len(payload['recent']) == 1 and payload['platforms'][0]['counts']['duplicate'] == 1
        task_id = payload['recent'][0]['id']
        detail = client.get(f'/api/tasks/{task_id}').json()
        assert detail['channel'] == 'feishu' and detail['platform_delivery']['state'] == 'sent'
        assert [item[1] for item in gateway.transport.texts] == ['ack', 'result']
        assert 'localhost' not in gateway.transport.texts[1][2]

    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        gateway = fixture_gateway(client)
        client.portal.call(gateway.process, incoming)
        assert not gateway.transport.texts and gateway.counters['duplicate'] == 1
        client.portal.call(gateway.process, Message('om_new', 'oc_demo_group', 'ou_demo', 'group', '你好', mentioned_bot=True))
        assert len(client.get('/api/tasks').json()) == 1
        assert gateway.transport.texts[-1][1] == 'reject' and '额度' in gateway.transport.texts[-1][2]


def test_office_pipeline_creates_and_delivers_files_in_local_test(tmp_path, monkeypatch):
    async def office(_settings, _role, schema, _instructions, _payload, _redact):
        if schema is Plan:
            return Plan(objective='整理会议', steps=['核验会议原文'], research='none', deliverables=['docx', 'xlsx'])
        if schema is Verification:
            return Verification(status='verified', summary='本地夹具',
                                conclusions=[Conclusion(text='周五发布', excerpt='决定周五发布')],
                                actions=[ActionItem(item='准备发布材料', owner='示例成员', deadline='周四',
                                                    excerpt='示例成员周四准备发布材料')])
        return ReportDraft(title='测试会议纪要', overview='已记录发布日期和准备工作。')

    monkeypatch.setattr(smart, 'structured', office)
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        gateway = fixture_gateway(client)
        message = Message('om_meeting', 'oc_demo_group', 'ou_demo', 'group',
                          '/办公 决定周五发布。示例成员周四准备发布材料。生成 Word 纪要和 Excel 行动清单。', mentioned_bot=True)
        client.portal.call(gateway.process, message)
        delivered = {name.split('.')[-1]: data for _, name, data in gateway.transport.files}
        assert set(delivered) == {'docx', 'xlsx'}
        assert any('准备发布材料' in row.text for row in Document(BytesIO(delivered['docx'])).paragraphs)
        workbook = load_workbook(BytesIO(delivered['xlsx']), read_only=True)
        assert workbook.worksheets[0]['B2'].value == '示例成员'
        workbook.close()
        saved = client.get('/api/integrations').json()['recent'][0]
        route = '/api/tasks/' + saved['id']
        events = [json.loads(row[6:]) for row in client.get(route + '/events').text.splitlines() if row.startswith('data: ')]
        assert events[-1]['type'] == 'platform' and events[-1]['data']['state'] == 'sent'
        gateway.transport.reject_files = True
        client.portal.call(gateway.process, Message('om_meeting_2', message.chat_id, message.sender_id, message.kind,
                                                   message.text, mentioned_bot=True))
        recent = client.get('/api/integrations').json()['recent'][0]
        assert recent['status'] == 'succeeded' and recent['delivery_state'] == 'partial'
        assert '附件发送失败' in gateway.transport.texts[-1][2]


def test_official_sdk_builds_reply_and_upload_requests_without_network(monkeypatch):
    settings = Settings(_env_file=None, feishu_app_id=SecretStr('cli_local_fixture'), feishu_app_secret=SecretStr('local-fixture'))
    gateway = FeishuTransport(settings, {'ou_demo'}, set())
    operations = []

    async def upload(request):
        body = request.request_body
        operations.append(('upload', body.file_name, body.file_type, body.file.read()))
        return SimpleNamespace(code=0, data={'file_key': 'file_local_fixture'})

    async def reply(request):
        body = request.request_body
        operations.append(('reply', request.message_id, body.msg_type, json.loads(body.content), body.uuid))
        return SimpleNamespace(code=0, data={'message_id': 'om_local_reply'})

    monkeypatch.setattr(gateway.channel.client.im.v1.file, 'acreate', upload)
    monkeypatch.setattr(gateway.channel.client.im.v1.message, 'areply', reply)

    async def run():
        await gateway.send_text('oc_demo', 'om_demo', 'ack', '确认')
        await gateway.send_file('oc_demo', 'om_demo', '示例.docx', b'local Office fixture')

    asyncio.run(run())
    assert operations[0][:4] == ('reply', 'om_demo', 'text', {'text': '确认'})
    assert operations[1] == ('upload', '示例.docx', 'stream', b'local Office fixture')
    assert operations[2][:4] == ('reply', 'om_demo', 'file', {'file_key': 'file_local_fixture'})
    assert operations[2][-1] != operations[0][-1]
