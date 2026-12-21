"""Find the user's app-specific Open ID without requesting contacts access."""

import asyncio
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from agentflow.integrations.feishu.transport import FeishuTransport
from agentflow.settings import Settings


def matches_challenge(message, challenge: str) -> bool:
    sender = message.sender
    if (message.chat_type != 'p2p' or sender.is_bot
            or not re.fullmatch(r'ou_[A-Za-z0-9_-]{2,126}', sender.open_id or '')):
        return False
    if message.content.kind == 'text':
        return message.content.text.strip() == challenge
    if message.content.kind == 'post':
        # The SDK renders an inline code span pasted from another application
        # as Markdown. Match the full rendered message, with only that wrapper allowed.
        return message.content_text.strip() in (challenge, f'`{challenge}`')
    return False


async def main() -> None:
    settings = Settings()
    if not (settings.feishu_app_id.get_secret_value().strip() and settings.feishu_app_secret.get_secret_value().strip()):
        sys.exit('请先在项目 .env 配置飞书 App ID 和 App Secret。')
    output = ROOT / '.cache/feishu-allowlist.local'
    if output.exists():
        sys.exit('已有 .cache/feishu-allowlist.local，请先使用或移走先前生成的名单。')
    channel = FeishuTransport(settings, set(), set(), pair_direct=True)
    loop = asyncio.get_running_loop()
    received = loop.create_future()
    challenge = 'Spec2QA 私聊配对 ' + secrets.token_urlsafe(12)

    def accept(open_id: str) -> None:
        if not received.done():
            received.set_result(open_id)

    def on_message(message) -> None:
        matched = matches_challenge(message, challenge)
        kind = message.content.kind if message.content.kind in ('text', 'post') else 'other'
        print(f'配对事件 kind={kind} matched={str(matched).lower()}', flush=True)
        if matched:
            loop.call_soon_threadsafe(accept, message.sender.open_id)

    channel.on('message', on_message)
    channel.on('reject', lambda _: print('配对事件被 SDK 过滤。', flush=True))
    try:
        await channel.start()
        print('请在 3 分钟内单聊机器人，发送以下本次配对文本。', flush=True)
        print(challenge, flush=True)
        open_id = await asyncio.wait_for(received, timeout=180)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('x', encoding='utf-8') as stream:
            stream.write(f'FEISHU_ALLOWED_OPEN_IDS={open_id}\n')
        print('已写入 .cache/feishu-allowlist.local。将该行复制到项目 .env 后重启 AgentFlow。')
    except TimeoutError:
        sys.exit('配对超时，未保存用户 ID。请检查飞书订阅和应用可用范围。')
    except Exception:
        sys.exit('配对未完成，请检查飞书凭证、事件订阅及网络。')
    finally:
        await channel.close()


if __name__ == '__main__':
    asyncio.run(main())
