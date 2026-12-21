import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import aiosqlite

from agentflow.core.llm import TaskError
from agentflow.integrations.messages import DuplicateMessage, IncomingMessage, PlatformReceipt
from agentflow.qa_store import QA_TABLES
from agentflow.research_schema import FileInfo, FileKind
from agentflow.schemas import Channel, DeliveryState, Status, TaskDetail, TaskEvent, TaskSummary


def now() -> str:
    return datetime.now(UTC).isoformat()


class TaskStore:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db
        self.db.row_factory = aiosqlite.Row
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self.lock:
            try:
                yield
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def setup(self) -> None:
        await self.db.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, prompt TEXT NOT NULL, mode TEXT NOT NULL, channel TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                result TEXT, error TEXT, screenshot_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS tasks_created ON tasks (created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
                type TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_task ON events (task_id, id);
            CREATE TABLE IF NOT EXISTS screenshots (
                task_id TEXT NOT NULL REFERENCES tasks(id), step INTEGER NOT NULL, png BLOB NOT NULL,
                PRIMARY KEY (task_id, step)
            );
            CREATE TABLE IF NOT EXISTS task_files (
                task_id TEXT NOT NULL REFERENCES tasks(id), id TEXT NOT NULL,
                format TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL,
                PRIMARY KEY (task_id, id), UNIQUE (task_id, format)
            );
            CREATE TABLE IF NOT EXISTS platform_receipts (
                channel TEXT NOT NULL, message_key TEXT NOT NULL, actor_key TEXT NOT NULL, created_at TEXT NOT NULL,
                task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id), state TEXT NOT NULL DEFAULT 'pending', error TEXT,
                PRIMARY KEY (channel, message_key)
            );
            CREATE INDEX IF NOT EXISTS platform_receipts_recent ON platform_receipts(channel, created_at DESC);
        ''')
        await self.db.executescript(QA_TABLES)
        async with self.transaction():
            columns = {row['name'] for row in await self.db.execute_fetchall('PRAGMA table_info(tasks)')}
            if 'knowledge_base_id' not in columns:
                await self.db.execute('ALTER TABLE tasks ADD COLUMN knowledge_base_id TEXT')
            if 'document_id' not in columns:
                await self.db.execute('ALTER TABLE tasks ADD COLUMN document_id TEXT')
            rows = await self.db.execute_fetchall("SELECT id FROM tasks WHERE status IN ('queued', 'running')")
            for row in rows:
                await self._set_status(row['id'], 'failed', error='服务已重启，执行中断。')
            rows = await self.db.execute_fetchall("SELECT task_id FROM platform_receipts WHERE state='pending'")
            for row in rows:
                await self._finish_delivery(row['task_id'], 'interrupted', '服务重启，平台发送已中断。')

    async def _insert_event(self, task_id: str, kind: str, data: dict) -> None:
        await self.db.execute(
            'INSERT INTO events (task_id, type, data, created_at) VALUES (?, ?, ?, ?)',
            (task_id, kind, json.dumps(data, ensure_ascii=False), now()),
        )

    async def create(self, message: IncomingMessage, *, group_request: dict | None = None,
                     group_origin: tuple[UUID, dict] | None = None) -> TaskDetail:
        task = TaskDetail(
            id=uuid4(), prompt=message.task.prompt, mode=message.task.mode, channel=message.channel,
            status='queued', created_at=now(), updated_at=now(),
            knowledge_base_id=message.task.knowledge_base_id, document_id=message.task.document_id,
        )
        async with self.transaction():
            if message.receipt:
                await self._check_intake(message.channel, message.receipt)
            await self.db.execute(
                '''INSERT INTO tasks (id, prompt, mode, channel, status, created_at, updated_at, knowledge_base_id, document_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (str(task.id), task.prompt, task.mode, task.channel, task.status,
                 task.created_at.isoformat(), task.updated_at.isoformat(),
                 str(task.knowledge_base_id) if task.knowledge_base_id else None,
                 str(task.document_id) if task.document_id else None),
            )
            await self._insert_event(str(task.id), 'status', {'status': 'queued'})
            if message.qa:
                await self.db.execute('INSERT INTO qa_tasks(task_id,request) VALUES (?,?)', (str(task.id), message.qa.model_dump_json()))
            if group_request is not None:
                await self.db.execute('INSERT INTO feishu_group_tasks(task_id, chat_key, data) VALUES (?, ?, ?)',
                                      (str(task.id), group_request['group'], json.dumps(group_request, ensure_ascii=False)))
            if group_origin is not None:
                origin, snapshot = group_origin
                updated = await self.db.execute('UPDATE feishu_group_tasks SET qa_id=?, data=? WHERE task_id=? AND qa_id IS NULL',
                                                (str(task.id), json.dumps(snapshot, ensure_ascii=False), str(origin)))
                if updated.rowcount != 1:
                    raise TaskError('群消息任务已转换或不存在。')
            if receipt := message.receipt:
                await self.db.execute('''INSERT INTO platform_receipts(channel, message_key, actor_key, created_at, task_id)
                    VALUES (?, ?, ?, ?, ?)''', (message.channel, receipt.message_key, receipt.actor_key, now(), str(task.id)))
                await self._insert_event(str(task.id), 'platform', {'state': 'pending', 'message': '已接收平台文本消息。'})
        return task

    async def _check_intake(self, channel: Channel, receipt: PlatformReceipt) -> None:
        duplicate = await self.db.execute_fetchall('SELECT 1 FROM platform_receipts WHERE channel=? AND message_key=?',
                                                   (channel, receipt.message_key))
        if duplicate:
            raise DuplicateMessage('平台消息已处理。')
        active = await self.db.execute_fetchall('''SELECT count(*) FROM platform_receipts p JOIN tasks t ON t.id=p.task_id
            WHERE p.channel=? AND t.status IN ('queued', 'running')''', (channel,))
        if active[0][0] >= receipt.max_concurrent:
            raise TaskError('机器人正在处理其他任务，请稍后发送新消息。')
        cutoff = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        counts = await self.db.execute_fetchall('''SELECT count(*), count(CASE WHEN actor_key=? THEN 1 END)
            FROM platform_receipts WHERE channel=? AND created_at>=?''', (receipt.actor_key, channel, cutoff))
        total, actor = counts[0]
        if total >= receipt.hourly_limit or actor >= receipt.user_hourly_limit:
            raise TaskError('机器人已达到每小时任务额度，请稍后重试。')

    async def _finish_delivery(self, task_id: str, state: DeliveryState, error: str | None) -> None:
        await self.db.execute('UPDATE platform_receipts SET state=?, error=? WHERE task_id=?', (state, error, task_id))
        await self._insert_event(task_id, 'platform', {'state': state, 'message': error or '已通过平台发送任务结果。'})

    async def finish_delivery(self, task_id: UUID, state: DeliveryState, error: str | None = None) -> None:
        async with self.transaction():
            await self._finish_delivery(str(task_id), state, error)

    async def recent_platform(self, limit: int = 10) -> list[dict]:
        async with self.lock:
            rows = await self.db.execute_fetchall('''SELECT t.id, t.prompt, t.mode, t.channel, t.status, t.created_at,
                t.updated_at, p.state AS delivery_state FROM platform_receipts p JOIN tasks t ON t.id=p.task_id
                ORDER BY p.created_at DESC LIMIT ?''', (limit,))
        return [dict(row) for row in rows]

    async def _set_status(self, task_id: str, status: Status, result=None, error=None) -> None:
        await self.db.execute(
            'UPDATE tasks SET status=?, result=?, error=?, updated_at=? WHERE id=?',
            (status, result, error, now(), task_id),
        )
        await self._insert_event(task_id, 'status', {'status': status, 'result': result, 'error': error})

    async def set_status(self, task_id: UUID, status: Status, *, result=None, error=None) -> None:
        async with self.transaction():
            await self._set_status(str(task_id), status, result, error)

    async def event(self, task_id: UUID, kind: str, data: dict) -> None:
        async with self.transaction():
            await self._insert_event(str(task_id), kind, data)

    async def screenshot(self, task_id: UUID, step: int, png: bytes) -> None:
        async with self.transaction():
            await self.db.execute('INSERT INTO screenshots VALUES (?, ?, ?)', (str(task_id), step, png))
            await self.db.execute('UPDATE tasks SET screenshot_count=screenshot_count+1 WHERE id=?', (str(task_id),))
            await self._insert_event(str(task_id), 'screenshot', {'step': step})

    async def get_screenshot(self, task_id: UUID, step: int) -> bytes | None:
        async with self.lock:
            rows = await self.db.execute_fetchall(
                'SELECT png FROM screenshots WHERE task_id=? AND step=?', (str(task_id), step),
            )
        return rows[0]['png'] if rows else None

    async def save_file(self, task_id: UUID, kind: FileKind, name: str, content: bytes) -> FileInfo:
        info = FileInfo(id=uuid4(), format=kind, name=name, size=len(content))
        async with self.transaction():
            await self.db.execute(
                'INSERT INTO task_files VALUES (?, ?, ?, ?, ?, ?)',
                (str(task_id), str(info.id), info.format, info.name, info.size, content),
            )
            await self._insert_event(str(task_id), 'file', info.model_dump(mode='json'))
        return info

    async def get_file(self, task_id: UUID, file_id: UUID) -> tuple[FileInfo, bytes] | None:
        async with self.lock:
            rows = await self.db.execute_fetchall(
                'SELECT id, format, name, size, content FROM task_files WHERE task_id=? AND id=?',
                (str(task_id), str(file_id)),
            )
            if not rows:
                rows = await self.db.execute_fetchall('SELECT id,format,name,size,content FROM qa_artifacts WHERE task_id=? AND id=?',
                                                      (str(task_id), str(file_id)))
        if not rows:
            return None
        return FileInfo.model_validate(dict(rows[0])), rows[0]['content']

    async def get(self, task_id: UUID) -> TaskDetail | None:
        async with self.lock:
            rows = await self.db.execute_fetchall('SELECT * FROM tasks WHERE id=?', (str(task_id),))
            if not rows:
                return None
            fields = dict(rows[0])
            if fields['mode'] in ('smart', 'browser'):
                events = await self.db.execute_fetchall(
                    '''SELECT type, data FROM events WHERE task_id=? AND type IN ('plan', 'sources', 'verification')
                       ORDER BY id''', (str(task_id),),
                )
                for event in events:
                    data = json.loads(event['data'])
                    fields[event['type']] = data['sources'] if event['type'] == 'sources' else data
            if fields['mode'] in ('smart', 'qa_run', 'feishu_group'):
                files = await self.db.execute_fetchall(
                    'SELECT id, format, name, size FROM task_files WHERE task_id=? ORDER BY format', (str(task_id),),
                )
                fields['files'] = [dict(file) for file in files]
            if fields['channel'] != 'web':
                receipt = await self.db.execute_fetchall('SELECT state, error FROM platform_receipts WHERE task_id=?', (str(task_id),))
                if receipt:
                    fields['platform_delivery'] = dict(receipt[0])
        return TaskDetail.model_validate(fields)

    async def history(self, limit: int, offset: int) -> list[TaskSummary]:
        async with self.lock:
            rows = await self.db.execute_fetchall(
                '''SELECT id, prompt, mode, channel, status, created_at, updated_at FROM tasks
                   ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?''', (limit, offset),
            )
        return [TaskSummary.model_validate(dict(row)) for row in rows]

    async def events_after(self, task_id: UUID, cursor: int) -> tuple[list[TaskEvent], bool]:
        async with self.lock:
            rows = await self.db.execute_fetchall(
                'SELECT id, type, data, created_at FROM events WHERE task_id=? AND id>? ORDER BY id LIMIT 100',
                (str(task_id), cursor),
            )
            state = await self.db.execute_fetchall('''SELECT t.status, p.state AS delivery FROM tasks t
                LEFT JOIN platform_receipts p ON p.task_id=t.id WHERE t.id=?''', (str(task_id),))
        events = [TaskEvent.model_validate({**dict(row), 'data': json.loads(row['data'])}) for row in rows]
        finished = state[0]['status'] in ('succeeded', 'partial', 'failed') and state[0]['delivery'] != 'pending'
        return events, finished and len(rows) < 100
