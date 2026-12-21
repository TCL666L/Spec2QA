"""Use the pinned official SDK for the long connection, replies and files."""

import asyncio
import logging
from uuid import NAMESPACE_URL, uuid5

from lark_oapi.api.im.v1 import ListMessageRequest
from lark_oapi.channel import (
    FeishuChannel, InboundConfig, MediaCapabilities, MediaSource, NameCacheConfig, OutboundConfig,
    PolicyConfig, RetryConfig, SafetyConfig, TextBatchConfig,
)


class FeishuDeliveryError(Exception):
    pass


class FeishuHistoryError(Exception):
    pass


class FeishuTransport:
    def __init__(self, settings, users: set[str], chats: set[str], *, pair_direct: bool = False, pair_group: bool = False):
        # SDK diagnostics can contain signed socket URLs, event bodies or raw API responses.
        logging.getLogger('Lark').disabled = True
        self.chats = frozenset(chats)
        self.channel = FeishuChannel(
            app_id=settings.feishu_app_id.get_secret_value().strip(),
            app_secret=settings.feishu_app_secret.get_secret_value().strip(),
            transport='ws',
            policy=PolicyConfig(dm_policy='disabled' if pair_group else 'open' if pair_direct else 'allowlist' if users else 'disabled',
                                allow_from=sorted(users), group_policy='open' if pair_group else 'allowlist' if chats else 'disabled',
                                group_allowlist=sorted(chats),
                                require_mention=True, respond_to_mention_all=False),
            inbound=InboundConfig(expand_merge_forward=False, fetch_interactive_card=False,
                                  reaction_notifications='off', name_cache=NameCacheConfig(enabled=False),
                                  media_capabilities=MediaCapabilities(False, False, False, False, False)),
            name_lookup=lambda _: {},
            safety=SafetyConfig(text_batch=TextBatchConfig(delay_ms=0, long_delay_ms=0, max_messages=1)),
            outbound=OutboundConfig(retry=RetryConfig(max_attempts=2, base_delay_ms=350)),
        )

    @property
    def identity(self):
        return self.channel.bot_identity

    def on(self, event, handler):
        self.channel.on(event, handler)

    async def start(self) -> None:
        await self.channel.start_background(timeout=25)
        if not self.channel.is_ready:
            raise ConnectionError('Feishu WebSocket not ready')

    async def close(self) -> None:
        await self.channel.stop_background()

    async def send_text(self, chat_id: str, message_id: str, operation: str, body: str) -> None:
        await self._reply(chat_id, message_id, operation, {'text': body})

    async def send_file(self, chat_id: str, message_id: str, filename: str, contents: bytes, *, operation: str | None = None) -> None:
        if not message_id and chat_id not in self.chats:
            raise FeishuDeliveryError('群聊未获授权。')
        if not contents or len(contents) > 30_000_000:
            raise FeishuDeliveryError('文件为空或超过飞书 30 MB 限制。')
        try:
            async with asyncio.timeout(20):
                key = await self.channel.upload_media(MediaSource(kind='buffer', buffer=contents),
                                                      kind='file', file_name=filename, file_type='stream')
        except Exception:
            raise FeishuDeliveryError('飞书文件上传失败，请检查文件上传权限和网络。') from None
        await self._reply(chat_id, message_id, operation or filename, {'file': {'source': MediaSource(kind='key', key=key)}})

    async def _reply(self, chat_id: str, message_id: str, operation: str, content: dict) -> None:
        # The SDK sends to the original message using the platform reply API.
        options = {'uuid': str(uuid5(NAMESPACE_URL, f'agentflow:feishu:{message_id or chat_id}:{operation}'))}
        if message_id:
            options.update(reply_to=message_id, reply_target_gone='fail')
        elif chat_id not in self.chats:
            raise FeishuDeliveryError('群聊未获授权。')
        try:
            async with asyncio.timeout(12):
                result = await self.channel.send(chat_id, content, options)
        except Exception:
            raise FeishuDeliveryError('飞书回复失败，请检查网络及应用发信权限。') from None
        if not result.success:
            code = getattr(result.error, 'raw_code', None)
            suffix = f'（飞书错误码 {code}）' if isinstance(code, int) else ''
            raise FeishuDeliveryError(f'飞书未接受回复{suffix}。')

    async def history_page(self, chat_id, start, end, cursor=None):
        if chat_id not in self.chats:
            raise FeishuHistoryError('群聊未获授权。')
        query = (ListMessageRequest.builder().container_id_type('chat').container_id(chat_id)
                 .start_time(str(int(start.timestamp()))).end_time(str(int(end.timestamp()) + 1))
                 .sort_type('ByCreateTimeDesc').page_size(50))
        if cursor:
            query.page_token(cursor)
        try:
            async with asyncio.timeout(12):
                response = await self.channel.client.im.v1.message.alist(query.build())
        except Exception:
            raise FeishuHistoryError('飞书历史接口连接失败或超时，请检查网络。') from None
        if not response.success() or response.data is None:
            code = response.code if isinstance(response.code, int) else 0
            raise FeishuHistoryError(
                f'飞书历史接口返回错误（{code}）。请确认机器人在该群，应用已发布，'
                '并开通 im:message.group_msg 及 im:message:readonly（已有 im:message 可沿用）。'
            )
        return response.data.items or [], response.data.has_more, response.data.page_token
