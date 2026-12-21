"""Authorize one opt-in group via an explicit @ mention from a configured user."""

import asyncio
import codecs
import os
import re
import secrets
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from dotenv import dotenv_values

from agentflow.integrations.feishu.gateway import directed_message, identifiers
from agentflow.integrations.feishu.transport import FeishuTransport
from agentflow.settings import Settings


def matches_group_challenge(message, users, challenge, identity=None):
    if (message.chat_type not in {'group', 'topic'} or message.sender.is_bot or message.sender.open_id not in users
            or not re.fullmatch(r'oc_[A-Za-z0-9_-]{2,126}', message.chat_id or '')):
        return False
    if message.content.kind not in {'text', 'post'}:
        return False
    text, mentioned = directed_message(message, identity)
    return mentioned and text in (challenge, f'`{challenge}`')


def write_chat(path, chat):
    existing = path.read_bytes()
    decoded = existing.decode('utf-8-sig')
    values = dotenv_values(path, encoding='utf-8-sig', interpolate=False)
    ids = identifiers(values.get('FEISHU_ALLOWED_CHAT_IDS') or '', 'oc')
    if chat in ids:
        return
    ids.add(chat)
    line = 'FEISHU_ALLOWED_CHAT_IDS=' + ','.join(sorted(ids))
    key = re.compile(r'(?m)^[ \t]*(?:export[ \t]+)?FEISHU_ALLOWED_CHAT_IDS[ \t]*=[^\r\n]*')
    if len(key.findall(decoded)) > 1:
        raise ValueError('群允许名单重复。')
    newline = '\r\n' if '\r\n' in decoded else '\n'
    updated = key.sub(line, decoded) if key.search(decoded) else decoded.rstrip('\r\n') + newline + line + newline
    output = updated.encode('utf-8')
    cache = path.parent / '.cache'
    cache.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=cache, delete=False) as temporary:
        pending = Path(temporary.name)
        temporary.write((codecs.BOM_UTF8 if existing.startswith(codecs.BOM_UTF8) else b'') + output)
    try:
        if path.read_bytes() != existing:
            raise ValueError('.env 刚刚被其他程序修改。')
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


async def main():
    settings = Settings()
    users = identifiers(settings.feishu_allowed_open_ids.get_secret_value(), 'ou')
    if not users or not settings.feishu_app_id.get_secret_value() or not settings.feishu_app_secret.get_secret_value():
        sys.exit('请先在 .env 配置飞书凭证和现有个人允许名单。')
    transport = FeishuTransport(settings, users, set(), pair_group=True)
    loop = asyncio.get_running_loop()
    matched = loop.create_future()
    challenge = 'Spec2QA 群配对 ' + secrets.token_urlsafe(8)

    def accept(chat):
        if not matched.done():
            matched.set_result(chat)

    def on_message(message):
        if matches_group_challenge(message, users, challenge, transport.identity):
            loop.call_soon_threadsafe(accept, message.chat_id)
        else:
            print('收到飞书事件，但未通过群配对校验。', flush=True)

    def rejected(event):
        reason = {'policy_sender_not_allowed': '发送账号不在个人允许名单',
                  'policy_no_mention': 'SDK 未识别到机器人被 @',
                  'policy_group_disabled': 'SDK 将会话识别为禁用群'}.get(event.reason, '飞书 SDK 授权策略')
        print(f'收到事件，已过滤：{reason}。', flush=True)

    transport.on('message', on_message)
    transport.on('reject', rejected)
    try:
        await transport.start()
        print(challenge, flush=True)
        print('配对监听就绪。请在 5 分钟内在专用测试群 @ 当前机器人，再输入上述普通文本。', flush=True)
        write_chat(ROOT / '.env', await asyncio.wait_for(matched, timeout=300))
        print('已将匹配的授权群写入本机 .env。', flush=True)
    except TimeoutError:
        sys.exit('配对超时，没有修改 .env。请核对群 @ 机器人权限及应用发布状态。')
    except Exception:
        sys.exit('配对未完成。请核对本机配置、飞书订阅与连接。')
    finally:
        await transport.close()


if __name__ == '__main__':
    asyncio.run(main())
