import asyncio
import json
import os
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from agentflow.qa_collections import CollectionEvidence, CollectionItem
from agentflow.qa_execution import (BrowserAction, CaseDraft, check_result, compile_reviewed_case, confirmed_repair,
                                    validate_case)
from agentflow.qa_page import PageBoundary
from agentflow.qa_schema import ClaimSource, Evidence, EvidenceElement, Expectation, Observation, Requirement, Step, TestCase as DesignCase
from agentflow.settings import Settings


TARGET = 'http://127.0.0.1:8765/products'
CATALOG = [('松木托盘', '¥35'), ('棉布袋', '¥59'), ('折叠灯', '¥18')]
FIELD_RULE = '每个商品必须显示名称和价格。'
PRICES = '每个商品应显示名称和以下价格。\n松木托盘 · ¥35；棉布袋 · ¥59；折叠灯 · ¥18。'
MATCH = '有关键词时，只显示名称与关键词匹配的商品。'
EMPTY = '没有匹配的商品时应给出提示。'
SETTINGS = Settings()


def source(kind, rule, query=None):
    evidence = Evidence(ambiguities=[], requirements=[Requirement(id='R1', title='列表规则', rule=rule, source_id='S1', quote=rule)],
        sources=[ClaimSource(id='S1', name='独立需求', locator='原文', content=rule)],
        observation=Observation(url=TARGET, status=200, elements=[
            EvidenceElement(id='list', role='ul', label='展示区', locator='#catalog'),
            EvidenceElement(id='term', role='text', label='关键字', locator='#term'),
            EvidenceElement(id='submit', role='button', label='查找', locator='#apply'),
        ], collections=[CollectionEvidence(element_id='list', items=[CollectionItem(name=n, price=p) for n, p in CATALOG])]))
    steps = [Step(action='navigate', detail='打开列表')]
    if query is not None:
        steps.extend([Step(action='enter', detail=f'输入关键字“{query}”', element_id='term', value=query),
                      Step(action='submit', detail='查找条目', element_id='submit')])
    design = DesignCase(id='CASE-1', requirement_ids=['R1'], module='列表', title='核对商品列表', type='normal', priority='P0',
        preconditions='', data='' if query is None else f'关键字={query}', steps=steps, expected=rule, expected_basis='requirement',
        assertions=[Expectation(kind=kind, detail=rule, element_id='list', value='')])
    return evidence, design


def candidate(kind, rule, query=None):
    evidence, design = source(kind, rule, query)
    draft = compile_reviewed_case(design, evidence, TARGET, SETTINGS, False)
    checked = validate_case(draft, design, evidence, TARGET, SETTINGS)
    assert not checked.issues
    return evidence, design, checked


def test_container_text_cannot_replace_required_row_discovery():
    evidence, design, checked = candidate('item_fields', FIELD_RULE)
    draft = CaseDraft(id=design.id, steps=checked.steps, assertions=[
        checked.assertions[0].model_copy(update={'op': 'contains', 'expected': '松木托盘', 'collection': None})])
    issues = validate_case(draft, design, evidence, TARGET, SETTINGS).issues
    assert any('整段文字断言不足' in issue for issue in issues)


def test_repair_retains_predicate_values_and_operation_scope():
    evidence, design, check = candidate('item_fields', PRICES)
    wrong = check.model_copy(deep=True)
    wrong.assertions[0].selector = '#unknown'
    assert confirmed_repair(wrong, check, evidence)
    changed = {}
    for mutation in ('delete', 'weaken', 'alter_price', 'extra_nav', 'extra_submit', 'extra_click'):
        repair = check.model_copy(deep=True)
        if mutation == 'delete':
            repair.assertions.clear()
        elif mutation == 'weaken':
            repair.assertions[0].collection.require_prices = False
        elif mutation == 'alter_price':
            repair.assertions[0].collection.items[0].price = '¥99'
        else:
            op = {'extra_nav': 'navigate', 'extra_submit': 'submit', 'extra_click': 'click'}[mutation]
            repair.steps.append(BrowserAction(op=op, selector='#apply', value='/cart' if op == 'navigate' else ''))
        changed[mutation] = confirmed_repair(wrong, repair, evidence)
    assert not any(changed.values())
    export('repair', {'before': wrong.model_dump(), 'accepted': check.model_dump(), 'rejected_changes': changed})


def export(name, result):
    if output := os.environ.get('SPEC2QA_V261_TEST_EVIDENCE'):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{name}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')


@pytest.mark.parametrize('variant,kind,rule,query,rows,notice,passed', [
    ('normal_rows', 'item_fields', FIELD_RULE, None, CATALOG, '', True),
    ('missing_price', 'item_fields', FIELD_RULE, None, [*CATALOG[:1], ('棉布袋', ''), CATALOG[2]], '', False),
    ('normal_independent_prices', 'item_fields', PRICES, None, CATALOG, '', True),
    ('swapped_prices', 'item_fields', PRICES, None, [('松木托盘', '¥59'), ('棉布袋', '¥35'), CATALOG[2]], '', False),
    ('matching_item', 'matching_items', MATCH, '棉布袋', CATALOG[1:2], '', True),
    ('unexpected_item', 'matching_items', MATCH, '棉布袋', CATALOG[1:], '', False),
    ('empty_alt_notice', 'empty_result', EMPTY, '海边风筝', [], '没有匹配的商品。', True),
    ('empty_unrelated_notice', 'empty_result', EMPTY, '海边风筝', [], '查找功能加载完成。', False),
    ('empty_with_stale_item', 'empty_result', EMPTY, '海边风筝', CATALOG[:1], '没有匹配的商品。', False),
    ('empty_no_notice', 'empty_result', EMPTY, '海边风筝', [], '', False),
])
def test_real_browser_collection_checks(variant, kind, rule, query, rows, notice, passed):
    _, _, checked = candidate(kind, rule, query)

    async def exercise():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={'width': 900, 'height': 550})
                cards = ''.join(f'<li><span itemprop="name">{name}</span> · '
                                f'<span itemprop="price">{price}</span></li>' for name, price in rows)
                status = f'<li role="status">{notice}</li>' if notice else ''
                await page.set_content(f'<meta charset="utf-8"><main><h1>样品目录</h1><ul id="catalog">{cards}{status}</ul></main>')
                result = await check_result(page, PageBoundary(TARGET, SETTINGS, None), checked.assertions[0])
                if output := os.environ.get('SPEC2QA_V261_TEST_EVIDENCE'):
                    await page.screenshot(path=Path(output) / f'{variant}.png')
                return result
            finally:
                await browser.close()

    result = asyncio.run(exercise())
    export(variant, {'requirement_excerpt': rule, 'assertion': result})
    assert result['passed'] is passed
