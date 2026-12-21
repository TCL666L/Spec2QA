"""Bounded retrieval with a Tavily adapter derived from GPT Researcher (Apache-2.0)."""

import asyncio
import base64
import re
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

import httpx

from agentflow.research_schema import Plan, Source
from agentflow.settings import Settings

REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}')


def web_url(value: str, domains: list[str]) -> str | None:
    try:
        url = urlsplit(value)
        if (url.scheme in ('http', 'https') and url.hostname in domains and url.port in (None, 80, 443)
                and not url.username and not url.password and len(value) <= 450):
            return url._replace(fragment='').geturl()
    except ValueError:
        pass
    return None


def failure_reason(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f'HTTP {error.response.status_code}'
    if isinstance(error, TimeoutError | httpx.TimeoutException):
        return '请求超时'
    return type(error).__name__


def limit_reached(error: Exception) -> bool:
    return isinstance(error, httpx.HTTPStatusError) and (
        error.response.status_code == 429
        or (error.response.status_code == 403 and error.response.headers.get('x-ratelimit-remaining') == '0')
    )


def readme_excerpt(text: str) -> str:
    lines = [line.strip() for line in text[:20_000].splitlines()
             if line.strip() and not line.lstrip().startswith(('<', '[![', '![', '|'))]
    return '\n'.join(lines)[:2100]


async def github_get(client: httpx.AsyncClient, path: str) -> httpx.Response:
    response = await client.get(path)
    # GitHub redirects renamed repositories via their numeric repository IDs.
    for _ in range(2):
        if response.status_code not in (301, 302, 307, 308) or 'location' not in response.headers:
            break
        target = response.url.join(response.headers['location'])
        if (target.scheme != 'https' or target.host != 'api.github.com' or target.port not in (None, 443)
                or not re.fullmatch(r'/(?:repositories/\d+|repos/[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+)', target.path)):
            break
        response = await client.get(target)
    response.raise_for_status()
    return response


class ResearchAgent:
    def __init__(self, settings: Settings, domains: list[str], redact: Callable[[str], str]):
        self.settings = settings
        self.domains = domains
        self.redact = redact

    async def run(self, plan: Plan, current: list[Source], supplement: str,
                  repositories: list[str], emit: Callable) -> list[Source]:
        if plan.research == 'github':
            return await self.github(plan, current, supplement, repositories, emit)
        if plan.research == 'web':
            return await self.tavily([supplement] if supplement else plan.search_queries, emit)
        return []

    async def github(self, plan: Plan, current: list[Source], supplement: str,
                     repositories: list[str], emit: Callable) -> list[Source]:
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
        if token := self.settings.github_api_token.get_secret_value():
            headers['Authorization'] = f'Bearer {token}'
        followup = bool(supplement or repositories)
        queries = [supplement] if supplement else [] if followup else plan.search_queries
        candidates = [name for name in (repositories if followup else plan.repositories) if REPOSITORY.fullmatch(name)]
        found: dict[str, tuple[dict, str]] = {}
        core_limited, search_limited = asyncio.Event(), asyncio.Event()
        async with httpx.AsyncClient(base_url='https://api.github.com', headers=headers, timeout=12) as client:
            for query in queries:
                try:
                    response = await client.get('/search/repositories', params={'q': query[:220], 'per_page': 8})
                    response.raise_for_status()
                    results = response.json().get('items', [])
                    for item in results:
                        name = item.get('full_name', '')
                        if REPOSITORY.fullmatch(name):
                            found[name.lower()] = (item, str(response.url))
                            candidates.append(name)
                    emit('github.search', 'succeeded', f'GitHub 仓库检索返回 {len(results)} 条', query=query)
                except (httpx.HTTPError, ValueError, AttributeError, TypeError) as error:
                    emit('github.search', 'failed', f'GitHub 检索失败（{failure_reason(error)}）', query=query)
                    if limit_reached(error):
                        search_limited.set()
                        break

            existing = {source.title.lower() for source in current if source.kind == 'github'}
            unique = dict.fromkeys(name.lower() for name in candidates if name.lower() not in existing)
            remaining = 8 - len(existing)
            target = min(remaining, max(0, (plan.target_count or 5) - len(existing)))
            sources: list[Source] = []
            incomplete: list[Source] = []
            names = list(unique)[:remaining]
            cursor = 0
            while cursor < len(names) and len(sources) < target:
                batch = names[cursor:cursor + min(3, target - len(sources))]
                cursor += len(batch)
                responses = await asyncio.gather(*(
                    self.repository(client, name, found.get(name), core_limited, search_limited, emit) for name in batch
                ))
                for source in responses:
                    if source is not None and source.title.lower() not in existing:
                        existing.add(source.title.lower())
                        if source.license and source.stars is not None and source.readme_url:
                            sources.append(source)
                        else:
                            incomplete.append(source)
                            emit('github.evidence', 'partial', f'{source.title} 缺少许可证、Star 数或 README，继续核查候选仓库', url=source.url)
            return sources + incomplete[:max(0, target - len(sources))]

    async def repository(self, client: httpx.AsyncClient, name: str, hit: tuple[dict, str] | None,
                         core_limited: asyncio.Event, search_limited: asyncio.Event, emit: Callable) -> Source | None:
        path = f'/repos/{name}'
        api_url = f'https://api.github.com{path}'
        item = None
        if not core_limited.is_set():
            try:
                response = await github_get(client, path)
                api_url = str(response.url)
                item = response.json()
                if not isinstance(item, dict):
                    item = None
                    raise ValueError('Invalid GitHub object')
                emit('github.repository', 'succeeded', f'读取仓库元数据 {name}', url=api_url)
            except (httpx.HTTPError, ValueError) as error:
                emit('github.repository', 'failed', f'仓库详情未获取（{failure_reason(error)}）', url=api_url)
                if limit_reached(error):
                    core_limited.set()

        if item is None:
            if hit:
                item, api_url = hit
                emit('github.repository_search', 'succeeded', f'使用 GitHub 检索结果中的仓库元数据 {name}', url=api_url)
            elif core_limited.is_set() and not search_limited.is_set():
                try:
                    exact = await client.get('/search/repositories', params={'q': f'repo:{name}', 'per_page': 1})
                    exact.raise_for_status()
                    matches = exact.json().get('items', [])
                    item = next((row for row in matches if row.get('full_name', '').lower() == name.lower()), None)
                    api_url = str(exact.url)
                    emit('github.repository_search', 'succeeded' if item else 'partial', f'精确检索仓库 {name}', url=api_url)
                except (httpx.HTTPError, ValueError, AttributeError, TypeError) as error:
                    if limit_reached(error):
                        search_limited.set()
                    emit('github.repository_search', 'failed', f'精确检索失败（{failure_reason(error)}）', query=f'repo:{name}')
            if item is None:
                return None

        full_name = item.get('full_name', '')
        if (not isinstance(full_name, str) or not REPOSITORY.fullmatch(full_name)
                or item.get('private') is not False or item.get('fork') or item.get('archived')):
            return None
        url = web_url(item.get('html_url') or '', ['github.com'])
        if not url or urlsplit(url).path.strip('/').lower() != full_name.lower():
            return None
        path = f'/repos/{full_name}'
        excerpt = ''
        readme_url = None
        if not core_limited.is_set():
            try:
                readme = await client.get(f'{path}/readme')
                readme.raise_for_status()
                payload = readme.json()
                if payload.get('encoding') == 'base64':
                    excerpt = readme_excerpt(base64.b64decode(payload.get('content', '')).decode('utf-8', errors='replace'))
                if excerpt:
                    readme_url = f'https://api.github.com{path}/readme'
                    emit('github.readme', 'succeeded', f'读取项目 README {full_name}', url=readme_url)
            except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
                if limit_reached(error):
                    core_limited.set()
                emit('github.readme', 'failed', f'README 未获取（{failure_reason(error)}）', url=url)

        if not excerpt and isinstance(branch := item.get('default_branch'), str) and branch:
            raw_url = f'https://raw.githubusercontent.com/{full_name}/{quote(branch, safe="")}/README.md'
            try:
                # The public raw host receives no GitHub API authorization header.
                async with httpx.AsyncClient(timeout=10) as raw_client:
                    raw = await raw_client.get(raw_url)
                    raw.raise_for_status()
                excerpt = readme_excerpt(raw.text)
                if excerpt:
                    readme_url = raw_url
                    emit('github.public_readme', 'succeeded', f'读取仓库公开 README {full_name}', url=raw_url)
            except (httpx.HTTPError, ValueError) as error:
                emit('github.public_readme', 'failed', f'公开 README 未获取（{failure_reason(error)}）', url=raw_url)

        license_info = item.get('license') or {}
        license_id = license_info.get('spdx_id') if isinstance(license_info, dict) else None
        stars = item.get('stargazers_count')
        return Source(
            id=f'github:{full_name.lower()}', kind='github', title=full_name, url=url,
            summary=self.redact('\n'.join(filter(None, [str(item.get('description') or ''), excerpt]))),
            queried_at=datetime.now(UTC), api_url=api_url, readme_url=readme_url,
            stars=stars if type(stars) is int and stars >= 0 else None,
            license=license_id if license_id and license_id != 'NOASSERTION' else None,
        )

    async def tavily(self, queries: list[str], emit: Callable) -> list[Source]:
        # Adapted from GPT Researcher gpt_researcher/retrievers/tavily/tavily_search.py.
        key = self.settings.tavily_api_key.get_secret_value()
        if not queries:
            return []
        if not key or not self.domains:
            emit('tavily.search', 'skipped', '未配置通用搜索或可信域名')
            return []
        results: dict[str, Source] = {}
        async with httpx.AsyncClient(timeout=15) as client:
            for query in queries:
                # Tavily expects site constraints in include_domains rather than inline operators.
                query = re.sub(r'\bsite:\S+', '', query, flags=re.IGNORECASE).strip()
                if not query:
                    continue
                try:
                    response = await client.post('https://api.tavily.com/search', headers={'Authorization': f'Bearer {key}'}, json={
                        'query': query[:400], 'search_depth': 'basic', 'include_domains': self.domains, 'max_results': 4,
                    })
                    response.raise_for_status()
                    rows = response.json().get('results', [])
                    for item in rows:
                        url = web_url(item.get('url') or '', self.domains)
                        if url and self.redact(url) == url:
                            results[url] = Source(id=f'search:{url}', kind='search', url=url,
                                                  title=self.redact(str(item.get('title') or url)),
                                                  summary=self.redact(str(item.get('content') or ''))[:1600],
                                                  queried_at=datetime.now(UTC))
                    emit('tavily.search', 'succeeded', f'检索返回 {len(rows)} 条结果', query=query)
                except (httpx.HTTPError, ValueError, AttributeError, TypeError) as error:
                    emit('tavily.search', 'failed', f'通用检索失败（{failure_reason(error)}）', query=query)
        return list(results.values())[:8]
