"""Bounded DOM collection evidence and functional assertions."""

import re
from collections import Counter
from unicodedata import normalize

from pydantic import BaseModel, Field


COLLECTION_OPS = {'item_fields', 'item_set', 'matching_items', 'empty_result'}
MAX_ROWS = 60
COLLECTIONS_JS = r'''() => Array.from(document.querySelectorAll('ul[id], ol[id], [role=list][id]'))
  .filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')
  .slice(0, 8).map(e => '#' + CSS.escape(e.id))'''
COLLECTION_JS = r'''e => {
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
  const children = Array.from(e.children).filter(visible);
  return {
    visible: Boolean(visible(e)),
    overflow: children.length > 60,
    unmapped: children.some(el => !el.matches('li,[role=listitem],[role=status],[role=alert]')),
    rows: children.filter(el => el.matches('li,[role=listitem]')).slice(0, 60).map(el => ({
      text: el.innerText.trim().slice(0, 321),
      name: Array.from(el.querySelectorAll('[itemprop=name]')).filter(visible).map(n => n.innerText.trim()).slice(0, 2),
      price: Array.from(el.querySelectorAll('[itemprop=price]')).filter(visible).map(n => n.innerText.trim()).slice(0, 2),
    })),
    notices: children.filter(el => el.matches('[role=status],[role=alert]')).slice(0, 8).map(el => el.innerText.trim().slice(0, 321)),
  };
}'''
CURRENCY = r'(?:[¥￥$€£]\s*[0-9]+(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?\s*(?:元|CNY|USD|EUR|GBP))'
PAIR = re.compile(rf'^(.+?)\s*[·•|:：—]\s*({CURRENCY})$', re.I)
AMOUNT = re.compile(rf'(?:{CURRENCY}|[0-9]+(?:[.,][0-9]{{1,2}})?)', re.I)
NO_RESULTS = re.compile(
    r'^(?:(?:未|没(?:有)?)找到(?:任何|相关|匹配的?)?(?:商品|产品|记录|结果|项目|条目)|'
    r'(?:没有|无|暂无)(?:任何|相关|匹配的?|搜索)*(?:商品|产品|记录|结果|项目|条目)|'
    r'no (?:matching |search )?(?:results|products|items|records)(?: found)?|'
    r'(?:0\s*(?:条|个)(?:匹配|搜索)?结果))[。.!！]?$' , re.I,
)


class CollectionItem(BaseModel):
    name: str = Field(max_length=160)
    price: str = Field(default='', max_length=50)


class CollectionEvidence(BaseModel):
    element_id: str
    items: list[CollectionItem] = Field(max_length=MAX_ROWS)


class CollectionExpectation(BaseModel):
    items: list[CollectionItem] = Field(default_factory=list, max_length=MAX_ROWS)
    require_prices: bool = False


def compact(text):
    return ' '.join(normalize('NFKC', text).split())


def decode_collection(raw):
    notices, items = list(raw['notices']), []
    complete = raw['visible'] and not raw['overflow'] and not raw['unmapped']
    for row in raw['rows']:
        text = compact(row['text'])
        if not row['name'] and not row['price'] and NO_RESULTS.fullmatch(text):
            notices.append(text)
            continue
        if row['name'] or row['price']:
            names, prices = row['name'], row['price']
            name = compact(names[0]) if len(names) == 1 else ''
            price = compact(prices[0]) if len(prices) == 1 else ''
        else:
            pair = PAIR.fullmatch(text)
            name, price = pair.groups() if pair else (text.rstrip(' ·•|:：—'), '')
        complete &= len(name) <= 160 and len(price) <= 50 and len(row['text']) < 321
        items.append(CollectionItem(name=name[:160], price=price[:50] if AMOUNT.fullmatch(price) else ''))
    return complete, items, notices


def assess_collection(op, expectation, complete, items, notices):
    if not complete:
        return False, '结果区域不可见、包含无法核对的行或超出数量上限。'
    if op == 'empty_result':
        passed = not items and any(NO_RESULTS.fullmatch(compact(notice)) for notice in notices)
        return passed, '' if passed else '需同时满足没有商品行、显示可识别的无匹配提示。'
    errors = [f'第 {i} 行缺少有效名称或价格' for i, item in enumerate(items, 1)
              if not item.name or expectation.require_prices and not item.price]
    if not items:
        errors.append('未找到商品行')
    identities = Counter(item.name for item in items)
    if op in {'item_set', 'matching_items'} and identities != Counter(item.name for item in expectation.items):
        errors.append('实际名称及出现次数与确认的集合不一致')
    expected_prices = {item.name: item.price for item in expectation.items if item.price}
    errors.extend(f'{item.name} 的价格与需求依据不一致' for item in items
                  if item.name in expected_prices and item.price != expected_prices[item.name])
    return not errors, '；'.join(errors)


def required_collection_ops(quotes):
    """Identify scope explicitly stated in requirements, never infer pricing or match rules."""
    result = set()
    for quote in quotes:
        value = compact(quote).casefold()
        if re.search(r'名称|品名|names?', value) and re.search(r'价格|售价|prices?', value) and re.search(
            r'显示|展示|每|逐|list|display|show|each|per (?:product|item)', value,
        ):
            result.add('item_fields')
        if re.search(r'空(?:白)?关键词|关键词为空|empty (?:keyword|query)', value) and re.search(r'全部|所有|all\b', value):
            result.add('item_set')
        if re.search(r'名称.{0,10}匹配|匹配.{0,5}名称|name.{0,12}match|match.{0,16}name', value) and re.search(r'只|仅|only', value):
            result.add('matching_items')
        if re.search(r'无匹配|没有匹配|未匹配|没有.{0,8}匹配|no (?:match|result)', value) and re.search(
            r'提示|告知|消息|message|notice|indicat', value,
        ):
            result.add('empty_result')
    return result


def quoted_prices(quotes, names):
    prices = {}
    for name in names:
        pattern = re.compile(rf'(?:^|[；;，、\n])\s*{re.escape(name)}\s*[·•|:：—]\s*({CURRENCY})(?![\d.,])', re.I)
        matches = {compact(match) for quote in quotes for match in pattern.findall(normalize('NFKC', quote))}
        if len(matches) > 1:
            raise ValueError('同一名称的明确报价存在冲突。')
        if matches:
            prices[name] = matches.pop()
    return prices
