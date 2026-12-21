import asyncio
import hashlib
import re
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from agentflow.core.llm import TaskError
from agentflow.integrations.messages import DuplicateMessage, IncomingMessage, PlatformReceipt, TaskIntake
from agentflow.runner import TaskRunner
from agentflow.schemas import Mode, TaskDetail, TaskInput
from agentflow.storage import now

TERMINAL = {'succeeded', 'partial', 'failed'}
COMMANDS = {'/对话': 'chat', '/chat': 'chat', '/办公': 'smart', '/smart': 'smart', '/知识库': 'knowledge', '/kb': 'knowledge'}
OFFICE = re.compile(r'会议记录|会议纪要|行动清单|待办事项|(?:生成|制作|导出|输出)[\s\S]{0,100}(?:word|docx|excel|xlsx)', re.I)
LOCAL_LINK = re.compile(r'(?i)(?:\bfile:(?:/{2,3})|https?://(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/\s]|$))[^\s<>，。；）]+')


def identifiers(value: str, prefix: str) -> set[str]:
    ids = {item.strip() for item in value.split(',') if item.strip()}
    if any(not re.fullmatch(prefix + r'_[A-Za-z0-9_-]{2,126}', item) for item in ids):
        raise ValueError('飞书允许名单应由逗号分隔的用户 open_id 或群 chat_id 组成。')
    return ids


def task_input(text: str, demo_base: UUID | None) -> TaskInput:
    parts = text.strip().split(maxsplit=1)
    command = parts[0].lower() if parts else ''
    route = COMMANDS.get(command)
    prompt = (parts[1] if len(parts) > 1 else '') if route else text.strip()
    if not prompt or len(prompt) > 4000:
        raise TaskError('请发送 1 至 4000 字符的任务文本。')
    if route == 'knowledge' and demo_base is None:
        raise TaskError('机器人尚未配置演示知识库。普通对话和办公任务仍可使用。')
    mode: Mode = 'smart' if route in ('smart', 'knowledge') or (route is None and OFFICE.search(prompt)) else 'chat'
    return TaskInput(prompt=prompt, mode=mode, knowledge_base_id=demo_base if route == 'knowledge' else None)


def official_transport(settings, users, chats):
    from agentflow.integrations.feishu.transport import FeishuTransport

    return FeishuTransport(settings, users, chats)


def directed_message(incoming, identity):
    """The SDK can dispatch a single message without setting its convenience flag."""
    bot_id = getattr(identity, 'open_id', None)
    text = incoming.content.text if incoming.content.kind == 'text' else incoming.content_text
    mentioned = bool(incoming.mentioned_bot)
    for mention in incoming.mentions:
        is_bot = mention.is_bot or bool(bot_id and getattr(mention, 'open_id', None) == bot_id)
        if not is_bot:
            continue
        mentioned = True
        if mention.key:
            text = text.replace(mention.key, '')
        if mention.name:
            text = text.lstrip().removeprefix('@' + mention.name)
    return text.strip(), mentioned


@dataclass(frozen=True)
class Message:
    message_id: str
    chat_id: str
    sender_id: str
    kind: str
    text: str
    bot_sender: bool = False
    mentioned_bot: bool = False


class FeishuGateway:
    def __init__(self, runner: TaskRunner, transport_factory=None):
        self.runner = runner
        self.intake: TaskIntake = runner
        self.settings = runner.settings
        self.store = runner.store
        self.transport_factory = transport_factory or official_transport
        self.transport = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.connection: asyncio.Task | None = None
        self.jobs: set[asyncio.Task] = set()
        self.rejections: dict[str, float] = {}
        self.users: set[str] = set()
        self.chats: set[str] = set()
        self.demo_base: UUID | None = None
        self.groups = None
        self.bot_name = runner.redact(self.settings.feishu_bot_name)[:80]
        self.configured = bool(self.settings.feishu_app_id.get_secret_value().strip() and
                               self.settings.feishu_app_secret.get_secret_value().strip())
        self.state = 'unconfigured'
        self.error: str | None = None
        self.updated_at = now()
        self.counters = {'accepted': 0, 'duplicate': 0, 'ignored': 0, 'limited': 0}

    def set_state(self, state: str, error: str | None = None) -> None:
        self.state, self.error, self.updated_at = state, error, now()
        if state == 'connected' and self.transport:
            identity = self.transport.identity
            if identity and identity.name:
                self.bot_name = self.runner.redact(identity.name)[:80]

    def status(self) -> dict:
        return {'platform': 'feishu', 'configured': self.configured, 'enabled': self.settings.feishu_enabled,
                'state': self.state, 'bot_name': self.bot_name if self.configured else None,
                'error': self.error, 'updated_at': self.updated_at, 'allowed_users': len(self.users),
                'allowed_chats': len(self.chats), 'demo_kb_enabled': self.demo_base is not None,
                'counts': self.counters.copy()}

    def start(self) -> None:
        if not self.configured:
            self.set_state('unconfigured', '请在 .env 中填写飞书 App ID 和 App Secret。' if self.settings.feishu_enabled else None)
            return
        if not self.settings.feishu_enabled:
            self.set_state('disabled')
            return
        try:
            self.users = identifiers(self.settings.feishu_allowed_open_ids.get_secret_value(), 'ou')
            self.chats = identifiers(self.settings.feishu_allowed_chat_ids.get_secret_value(), 'oc')
            raw_base = self.settings.feishu_demo_knowledge_base_id.strip()
            self.demo_base = UUID(raw_base) if raw_base else None
        except ValueError:
            self.set_state('error', '允许名单或演示知识库 ID 格式有误，请检查 .env。')
            return
        self.loop = asyncio.get_running_loop()
        self.set_state('connecting')
        self.connection = asyncio.create_task(self.connect())

    async def connect(self) -> None:
        try:
            # The pinned SDK initializes its WebSocket loop at import time.
            # Load it off the running FastAPI loop before the SDK starts its own transport.
            self.transport = await asyncio.to_thread(self.transport_factory, self.settings, self.users, self.chats)
            self.transport.on('message', self.on_sdk_message)
            self.transport.on('reconnecting', lambda: self.handoff(self.set_state, 'reconnecting'))
            self.transport.on('reconnected', lambda: self.handoff(self.set_state, 'connected'))
            self.transport.on('reject', lambda _: self.handoff(self.count, 'ignored'))
            await self.transport.start()
            self.set_state('connected')
        except Exception:
            self.set_state('error', '飞书长连接未建立，请检查凭证、机器人状态、事件订阅及网络。')

    def handoff(self, fn, *args) -> None:
        loop = self.loop
        if loop and not loop.is_closed():
            loop.call_soon_threadsafe(fn, *args)

    def on_sdk_message(self, incoming) -> None:
        group = incoming.chat_type in {'group', 'topic'}
        if incoming.content.kind != 'text' and not (group and incoming.content.kind == 'post'):
            return
        text, mentioned = directed_message(incoming, self.transport.identity)
        self.handoff(self.offer, Message(incoming.message_id, incoming.chat_id, incoming.sender.open_id,
                                        'group' if group else incoming.chat_type, text, incoming.sender.is_bot, mentioned))

    def authorized(self, message: Message) -> bool:
        if message.bot_sender or not (message.sender_id and message.message_id and message.chat_id):
            return False
        if message.kind == 'p2p':
            return message.sender_id in self.users
        return (message.kind == 'group' and message.mentioned_bot and message.chat_id in self.chats and
                (not self.users or message.sender_id in self.users))

    def count(self, name: str) -> None:
        self.counters[name] += 1

    def offer(self, message: Message) -> None:
        if self.loop is None:
            return
        if not self.authorized(message):
            self.count('ignored')
            return
        if len(self.jobs) >= 8:
            self.count('limited')
            return
        job = asyncio.create_task(self.process(message))
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    def key(self, value: str) -> str:
        app = self.settings.feishu_app_id.get_secret_value().strip()
        return hashlib.sha256(f'{app}\0{value}'.encode()).hexdigest()

    async def process(self, message: Message) -> None:
        if not self.authorized(message):
            self.count('ignored')
            return
        actor_key = self.key(message.sender_id)
        try:
            text = message.text
            for identifier in (message.sender_id, message.chat_id, message.message_id):
                text = text.replace(identifier, '[已隐藏]')
            if self.groups and message.kind == 'group':
                from agentflow.integrations.feishu.groups import GroupInput, command

                if message.sender_id in self.users:
                    await self.groups.verify_chat(message)
                action = command(text)
                if action:
                    if message.sender_id not in self.users:
                        self.count('ignored')
                        return
                    operation, period, focus = action
                    if operation == 'collect':
                        await self.groups.start(GroupInput(group=self.key(message.chat_id), period=period, focus=focus), message)
                    else:
                        await self.groups.bot_status(message, operation)
                    self.count('accepted')
                    return
            content = task_input(text, self.demo_base)
            receipt = PlatformReceipt(self.key(message.message_id), actor_key, self.settings.feishu_max_concurrent,
                                      self.settings.feishu_user_hourly_limit, self.settings.feishu_hourly_limit)
            created = await self.intake.submit(IncomingMessage('feishu', content, receipt,
                                                               allow_browser=message.kind != 'group'))
        except DuplicateMessage:
            self.count('duplicate')
            return
        except Exception as error:
            self.count('limited')
            reason = str(error) if isinstance(error, TaskError) else '机器人暂时无法接收任务，请稍后重试。'
            await self.reject(message, actor_key, reason)
            return
        self.count('accepted')
        try:
            confirmed = await self.send_text(message, 'ack', f'已接收任务。\n任务 ID {created.id}')
            if confirmed:
                await self.store.event(created.id, 'platform', {'state': 'pending', 'message': '已通过飞书发送接收确认。'})
            limit = 2 * max(self.settings.smart_timeout_seconds, self.settings.task_timeout_seconds) + 15
            async with asyncio.timeout(limit):
                task = created
                while task.status not in TERMINAL:
                    await asyncio.sleep(0.25)
                    task = await self.store.get(task.id)
            await self.deliver(message, task)
        except asyncio.CancelledError:
            await self.store.finish_delivery(created.id, 'interrupted', '服务关闭，飞书发送中断。')
            raise
        except Exception:
            await self.send_text(message, 'delivery-error', f'未能等待任务结果，请在 Spec2QA 历史查看。\n任务 ID {created.id}')
            await self.store.finish_delivery(created.id, 'failed', '未能等待或发送飞书任务结果。')

    async def reject(self, message: Message, actor_key: str, reason: str) -> None:
        cutoff = monotonic()
        self.rejections = {key: end for key, end in self.rejections.items() if end > cutoff}
        if actor_key not in self.rejections and len(self.rejections) < 100:
            self.rejections[actor_key] = cutoff + 20
            await self.send_text(message, 'reject', reason)

    async def send_text(self, message: Message, operation: str, text: str) -> bool:
        sanitized = LOCAL_LINK.sub('[本地链接已省略]', self.runner.redact(text))
        try:
            await self.transport.send_text(message.chat_id, message.message_id, operation, sanitized)
        except Exception:
            return False
        return True

    async def deliver(self, message: Message, task: TaskDetail, *, file_task_id: UUID | None = None) -> None:
        status = {'succeeded': '任务完成', 'partial': '任务部分完成', 'failed': '任务失败'}[task.status]
        result = (task.result or '').strip()
        if len(result) > 3500:
            result = result[:3500] + '\n…完整结果可在 Spec2QA 历史查阅。'
        text = '\n'.join(filter(None, (status, result, task.error, f'任务 ID {task.id}')))
        text_sent = await self.send_text(message, 'result', text)
        sent, missing = 0, []
        for file in task.files:
            try:
                stored = await self.store.get_file(file_task_id or task.id, file.id)
                if stored is None:
                    raise FileNotFoundError
                await self.transport.send_file(message.chat_id, message.message_id, file.name, stored[1])
                await self.store.event(task.id, 'platform', {'state': 'pending', 'message': f'飞书已发送 {file.name}。'})
                sent += 1
            except Exception:
                missing.append(file.name)
        if text_sent and not missing:
            await self.store.finish_delivery(task.id, 'sent')
        else:
            error = '飞书未发送全部结果。'
            if missing:
                error += '附件发送失败：' + '、'.join(missing) + '。请检查飞书文件权限和网络。'
                await self.send_text(message, 'missing-files', error)
            await self.store.finish_delivery(task.id, 'partial' if text_sent or sent else 'failed', error)

    async def close(self) -> None:
        self.loop = None
        jobs = list(self.jobs)
        if self.connection and not self.connection.done():
            jobs.append(self.connection)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        if self.transport:
            try:
                await self.transport.close()
            except Exception:
                pass
