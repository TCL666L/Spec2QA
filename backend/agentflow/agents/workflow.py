from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from agentflow.agents.browser import execute_browser
from agentflow.agents.chatbot import build_chatbot
from agentflow.core.llm import TaskError, get_profile
from agentflow.research_schema import Source
from agentflow.schemas import Mode
from agentflow.settings import Settings


class State(TypedDict, total=False):
    prompt: str
    mode: Mode
    route: Mode
    output: str
    result: str


def build_workflow(settings: Settings, task_dir: Path, redact: Callable[[str], str]):
    chatbot = build_chatbot(get_profile(settings))

    async def plan(state: State) -> dict:
        plan_text = (
            '核对允许访问的网站，检查页面并提取信息，最后汇总来源与结果。'
            if state['mode'] == 'browser' else '理解任务需求，调用文本模型，最后汇总回答。'
        )
        get_stream_writer()(('step', {'stage': 'plan', 'message': plan_text}))
        return {}

    async def classify(state: State) -> dict:
        route = state['mode']
        label = '浏览器任务' if route == 'browser' else '普通对话'
        get_stream_writer()(('step', {'stage': 'route', 'message': f'已选择{label}执行路径'}))
        return {'route': route}

    async def chat(state: State) -> dict:
        get_stream_writer()(('step', {'stage': 'execute', 'message': '正在调用文本模型'}))
        response = await chatbot.ainvoke({'messages': [
            SystemMessage(content='你是 Spec2QA 办公助手。按用户使用的语言直接回答。'),
            HumanMessage(content=state['prompt']),
        ]})
        return {'output': response['messages'][-1].text}

    async def browser(state: State) -> dict:
        writer = get_stream_writer()
        writer(('step', {'stage': 'execute', 'message': '正在准备 Browser Use 独立会话'}))
        observed: dict[str, Source] = {}

        async def screenshot(step: int, png: bytes) -> None:
            writer(('screenshot', {'step': step, 'png': png}))

        def observe(url: str, title: str, excerpt: str) -> None:
            parts = urlsplit(url)
            if parts.username or parts.password:
                return
            url = redact(parts._replace(query='', fragment='').geturl())
            observed[url] = Source(id=f'web:{url}', url=url, kind='web', title=redact(title),
                                   summary=redact(excerpt), queried_at=datetime.now(UTC))

        result = await execute_browser(
            state['prompt'], settings, task_dir, lambda data: writer(('browser', data)), screenshot, observe,
        )
        if observed:
            writer(('sources', {'sources': [source.model_dump(mode='json') for source in list(observed.values())[-3:]]}))
        return {'output': result}

    async def summarize(state: State) -> dict:
        result = state['output'].strip()
        if not result:
            raise TaskError('执行结束后没有收到可展示的结果。')
        get_stream_writer()(('step', {'stage': 'summarize', 'message': '已汇总执行结果'}))
        return {'result': result}

    graph = StateGraph(State)
    graph.add_node('plan', plan)
    graph.add_node('classify', classify)
    graph.add_node('chat', chat)
    graph.add_node('browser', browser)
    graph.add_node('summarize', summarize)
    graph.add_edge(START, 'plan')
    graph.add_edge('plan', 'classify')
    graph.add_conditional_edges('classify', lambda state: state['route'], {'chat': 'chat', 'browser': 'browser'})
    graph.add_edge('chat', 'summarize')
    graph.add_edge('browser', 'summarize')
    graph.add_edge('summarize', END)
    return graph.compile()
