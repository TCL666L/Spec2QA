"""Adapted from Agent Service Toolkit src/agents/chatbot.py (MIT)."""

from langchain_core.messages import BaseMessage, message_chunk_to_message
from langgraph.config import get_stream_writer
from langgraph.func import entrypoint

from agentflow.core.llm import ModelProfile, TaskError, get_model


def build_chatbot(profile: ModelProfile):
    @entrypoint()
    async def chatbot(
        inputs: dict[str, list[BaseMessage]],
        *,
        previous: dict[str, list[BaseMessage]] | None,
    ):
        messages = inputs['messages']
        if previous:
            messages = previous['messages'] + messages
        model = get_model(profile)
        combined = None
        async for chunk in model.astream(messages):
            if chunk.text:
                get_stream_writer()(('token', {'text': chunk.text}))
            combined = chunk if combined is None else combined + chunk
        if combined is None:
            raise TaskError('模型未返回响应。')
        response = message_chunk_to_message(combined)
        return entrypoint.final(
            value={'messages': [response]}, save={'messages': messages + [response]}
        )

    return chatbot
