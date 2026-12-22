"""Network boundary shared by dynamic observation and functional Playwright runs."""

import asyncio
import ipaddress
import re
import socket
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit

import httpx

from agentflow.core.llm import TaskError

LOCAL_PAGES = {
    8765: {'/login', '/products', '/cart', '/injection', '/redirect', '/missing'},
    8766: {'/booking', '/booking-live', '/booking.js'},
    8767: {'/login', '/products', '/cart'},
}
LOCAL_FORMS = {(8765, '/login'), (8767, '/login')}
LOCAL_READ_FORMS = {(8765, '/products'), (8767, '/products')}
DENIED_WORDS = re.compile(r'(^|[\W_])(?:delete|remove|destroy|transfer|payment|pay|checkout|purchase|register|logout)(?=$|[\W_])', re.I)
PRIVATE_QUERY = re.compile(r'(?:password|secret|token|credential|api.?key|session)', re.I)
LAUNCH_ARGS = ['--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=<-loopback>',
               '--disable-background-networking', '--disable-quic']


def authorized_url(url: str, settings) -> str:
    try:
        if len(url) > 1800 or re.search(r'[\s\\\x00-\x1f]', url):
            raise ValueError
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
        if not host or parts.username is not None or parts.password is not None:
            raise ValueError
        path = unquote(parts.path or '/')
        if '\\' in path or '%' in path or any(piece in {'.', '..'} for piece in path.split('/')) or re.search(r'[\x00-\x1f]', path):
            raise ValueError
        if re.search(r'%2f', parts.path, re.I) or DENIED_WORDS.search(path):
            raise ValueError
        if any(PRIVATE_QUERY.search(key) or DENIED_WORDS.search(key)
               or key.casefold() in {'action', 'op', 'do', 'method'} and DENIED_WORDS.search(value)
               for key, value in parse_qsl(parts.query, max_num_fields=30)):
            raise ValueError
        if host == '127.0.0.1' and parts.scheme == 'http' and path in LOCAL_PAGES.get(port, ()):
            return urlunsplit(('http', f'{host}:{port}', parts.path, parts.query, parts.fragment))
        allowed = {value.strip().lower() for value in settings.browser_allowed_domains.split(',')}
        if parts.scheme == 'https' and port in (None, 443) and host in allowed and re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host):
            try:
                ipaddress.ip_address(host)
            except ValueError:
                return urlunsplit(('https', host, parts.path or '/', parts.query, parts.fragment))
    except ValueError:
        pass
    raise TaskError('网址未获授权或包含不允许的地址、路径或查询参数。')


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}'


def relative_url(target: str, path: str, settings) -> str:
    if not path.startswith('/') or path.startswith('//'):
        raise TaskError('步骤与 URL 断言须使用站内相对路径。')
    result = authorized_url(urljoin(target, path), settings)
    if origin(result) != origin(target):
        raise TaskError('页面导航超出授权来源。')
    return result


def plan_path(target, value, settings):
    if value.startswith(('https://', 'http://')):
        url = authorized_url(value, settings)
        if origin(url) != origin(target):
            raise TaskError('页面导航超出授权来源。')
        parts = urlsplit(url)
        value = urlunsplit(('', '', parts.path, parts.query, parts.fragment))
    relative_url(target, value, settings)
    return value


def allowed_form(url: str, settings) -> bool:
    parts = urlsplit(url)
    approved = {value.strip().rstrip('/') for value in settings.qa_form_endpoints.split(',') if value.strip()}
    return not parts.query and not parts.fragment and (
        (parts.hostname == '127.0.0.1' and (parts.port, parts.path) in LOCAL_FORMS) or url in approved
    )


class PageBoundary:
    def __init__(self, target, settings, client, allow_submit=False):
        self.target, self.settings, self.client = target, settings, client
        self.allow_submit = allow_submit
        self.armed = None
        self.issue = ''
        self.phase = 'open'
        self.denial = None
        self.requests = 0
        self.redirects = 0
        self.ip = None

    async def install(self, context):
        host = urlsplit(self.target).hostname
        if host != '127.0.0.1':
            addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            ips = {ipaddress.ip_address(item[4][0]) for item in addresses}
            if not ips or any(not ip.is_global for ip in ips):
                raise TaskError('授权域名未解析到独立公网地址。')
            self.ip = sorted(ips, key=lambda ip: (ip.version, int(ip)))[0]
        await context.route('**/*', self.handle)
        await context.route_web_socket('**/*', self.close_socket)

    def deny(self, reason, method, resource):
        if self.denial is None:
            self.denial = {'reason': reason, 'method': method, 'resource': resource, 'phase': self.phase}
            self.issue = reason

    async def close_socket(self, route):
        self.deny('已拦截未授权的 WebSocket 请求。', 'WS', 'websocket')
        await route.close()

    def same_origin(self, url):
        clean = authorized_url(url, self.settings)
        if origin(clean) != origin(self.target):
            raise TaskError('网络请求超出授权来源。')
        return clean

    def arm(self, method, url):
        url = self.same_origin(url)
        parts = urlsplit(url)
        local_read = (method == 'get' and parts.hostname == '127.0.0.1' and not parts.query and not parts.fragment
                      and (parts.port, parts.path) in LOCAL_READ_FORMS)
        if not self.allow_submit or not (local_read or method == 'post' and allowed_form(url, self.settings)):
            raise TaskError('表单提交未获授权。')
        self.armed = (method.upper(), url)

    async def handle(self, route):
        request = route.request
        try:
            url = self.same_origin(request.url)
            method = request.method
            body = request.post_data_buffer
            if method == 'POST' and self.armed in {url, ('POST', url)} and request.is_navigation_request():
                self.armed = None
                if not (body and len(body) <= 4096 and request.headers.get('content-type', '').startswith('application/x-www-form-urlencoded')):
                    raise TaskError('提交只支持受限的 HTML 表单。')
            elif method == 'GET' and self.armed and self.armed[0] == 'GET' and request.is_navigation_request():
                parts = urlsplit(url)
                endpoint = urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))
                if endpoint != self.armed[1] or [key for key, _ in parse_qsl(parts.query, keep_blank_values=True)] != ['q']:
                    raise TaskError('搜索表单请求不符合已授权的只读入口。')
                self.armed = None
            elif method != 'GET':
                raise TaskError('已拦截未授权的写入请求。')
            self.requests += 1
            if self.requests > 50:
                raise TaskError('页面请求超过安全限额。')
            await self.forward(route, url, method, body)
        except TaskError as error:
            self.deny(str(error), request.method, request.resource_type)
            await route.abort()
        except (ValueError, httpx.HTTPError):
            if not self.denial and (request.is_navigation_request() or request.method != 'GET'):
                self.issue = '授权页面请求失败。'
            await route.abort()

    async def forward(self, route, url, method, body):
        headers = {key: value for key, value in (await route.request.all_headers()).items()
                   if key in {'accept', 'content-type', 'cookie', 'user-agent'}}
        parts = urlsplit(url)
        extensions = {}
        if self.ip is not None:
            host = f'[{self.ip}]' if self.ip.version == 6 else str(self.ip)
            headers['host'] = parts.hostname
            extensions['sni_hostname'] = parts.hostname
            url = urlunsplit(('https', host, parts.path, parts.query, ''))
        async with self.client.stream(method, url, headers=headers, content=body, extensions=extensions) as response:
            status = response.status_code
            cookie = response.headers.get_list('set-cookie')
            if 300 <= status < 400:
                if (status not in {301, 302, 303} or not route.request.is_navigation_request()
                        or not response.headers.get('location') or self.redirects >= 4):
                    raise TaskError(f'已阻止不受支持的 HTTP {status} 跳转。')
                landing = self.same_origin(urljoin(route.request.url, response.headers['location']))
                self.redirects += 1
                # Issue a new GET navigation so it goes through this same boundary.
                html = f'<meta http-equiv="refresh" content="0; url={escape(landing, quote=True)}">'
                safe = {'content-type': 'text/html; charset=utf-8', 'content-security-policy': "default-src 'none'"}
                if len(cookie) == 1:
                    safe['set-cookie'] = cookie[0]
                await route.fulfill(status=200, headers=safe, body=html)
                return
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 2_000_000:
                    raise TaskError('单个网页资源超过大小上限。')
            safe = {key: response.headers[key] for key in (
                'content-type', 'content-security-policy', 'x-content-type-options', 'referrer-policy',
            ) if key in response.headers}
            if len(cookie) == 1:
                safe['set-cookie'] = cookie[0]
            safe['content-security-policy'] = (safe.get('content-security-policy', '') + ", base-uri 'none'; "
                                               "form-action 'self'; object-src 'none'; frame-src 'none'").lstrip(', ')
            await route.fulfill(status=status, headers=safe, body=bytes(content))


@asynccontextmanager
async def guarded_page(browser, settings, target, allow_submit=False):
    context = await browser.new_context(service_workers='block', accept_downloads=False)
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            boundary = PageBoundary(target, settings, client, allow_submit)
            await boundary.install(context)
            page = await context.new_page()
            page.set_default_timeout(3000)
            yield page, boundary
    finally:
        await context.close()
