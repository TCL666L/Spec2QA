"""Open a public page with Browser Use and capture real DOM content without an LLM."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from agentflow.agents.browser import allowed_domains, make_browser


async def main() -> None:
    from browser_use import Tools

    url = 'https://example.com/'
    domains = await allowed_domains(url, 'example.com')
    screenshots = ROOT / 'docs' / 'screenshots'
    screenshots.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='browser-use-user-data-dir-', dir=ROOT / 'data', ignore_cleanup_errors=True) as profile:
        browser = make_browser(domains, Path(profile))
        try:
            async with asyncio.timeout(60):
                await browser.start()
                navigation = await Tools().registry.execute_action('navigate', {'url': url}, browser_session=browser)
                assert not navigation.error, navigation.error
                page = await browser.get_current_page()
                assert page is not None, 'Chromium did not open a page'
                async with asyncio.timeout(15):
                    while (title := await page.get_title()) != 'Example Domain':
                        await asyncio.sleep(0.2)
                body = await page.evaluate('() => document.querySelector("main")?.innerText || document.body.innerText')
                current_url = await browser.get_current_page_url()
                assert current_url == url and title == 'Example Domain' and 'documentation' in body, (current_url, title)
                shot = screenshots / 'browser-use-example.png'
                png = await browser.take_screenshot()
                assert png.startswith(b'\x89PNG\r\n\x1a\n')
                shot.write_bytes(png)
                print(json.dumps({
                    'timestamp': datetime.now(UTC).isoformat(), 'url': current_url,
                    'navigation': navigation.extracted_content, 'title': title, 'content': body,
                    'screenshot': str(shot.relative_to(ROOT)),
                }, ensure_ascii=False, indent=2))
        finally:
            await asyncio.wait_for(browser.kill(), timeout=12)


if __name__ == '__main__':
    asyncio.run(main())
