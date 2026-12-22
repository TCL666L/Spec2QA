"""Restricted Playwright plans, browser execution and deterministic Pytest export."""

import asyncio
import json
import re
from collections import Counter
from time import monotonic
from typing import Literal
from unicodedata import normalize
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agentflow.core.llm import TaskError
from agentflow.qa_collections import (COLLECTION_JS, COLLECTION_OPS, CURRENCY, CollectionExpectation, CollectionItem,
                                      assess_collection, compact, decode_collection, quoted_prices, required_collection_ops)
from agentflow.qa_page import DENIED_WORDS, LAUNCH_ARGS, authorized_url, guarded_page, plan_path, relative_url
from agentflow.qa_schema import Evidence, RangeRule, TestCase

SELECTOR = re.compile(r'#[a-zA-Z_][a-zA-Z0-9_-]{0,80}|[a-z]+\[name=[a-zA-Z_][a-zA-Z0-9_-]{0,80}\]|a\[href="/[a-zA-Z0-9_/-]{0,80}"\]')
SIDE_EFFECT_LABEL = re.compile(r'删除|付款|支付|转账|下单|注册|购买|提交订单|确认交易')
CASE_STATES = ('passed', 'failed', 'error', 'skipped')
MARKUP = re.compile(r'<\s*/?\s*[A-Za-z][^>]*>')
INPUT_OPS = {'fill', 'clear', 'select'}
TEXT_ROLES = {'text', 'password', 'number', 'email', 'search', 'tel', 'url', 'textarea', 'textbox', 'spinbutton',
              'date', 'time', 'datetime-local', 'month', 'week'}
SELECT_ROLES = {'select', 'combobox', 'listbox'}


class PlanModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class BrowserAction(PlanModel):
    op: Literal['navigate', 'fill', 'clear', 'select', 'click', 'submit', 'wait']
    selector: str = Field(default='', max_length=100)
    value: str = Field(default='', max_length=260)
    boundary_input: bool = False
    timeout_ms: int = Field(3000, ge=250, le=5000)


class BrowserCheck(PlanModel):
    op: Literal['text', 'contains', 'excludes', 'url', 'visible', 'hidden', 'value', 'invalid',
                'item_fields', 'item_set', 'matching_items', 'empty_result']
    selector: str = Field(default='', max_length=100)
    expected: str = Field(default='', max_length=420)
    timeout_ms: int = Field(2000, ge=250, le=5000)
    collection: CollectionExpectation | None = None


class CaseDraft(PlanModel):
    id: str = Field(min_length=1, max_length=30)
    steps: list[BrowserAction] = Field(max_length=10)
    assertions: list[BrowserCheck] = Field(max_length=6)


class PlanDraft(PlanModel):
    cases: list[CaseDraft] = Field(max_length=16)


class PlanRequest(PlanModel):
    version: int = Field(ge=1)
    case_ids: list[str] = Field(min_length=1, max_length=16)
    draft: PlanDraft | None = None


class RunRequest(PlanModel):
    plan_id: UUID
    case_ids: list[str] = Field(default_factory=list, max_length=16)
    target: str | None = Field(default=None, max_length=600)
    authorized: Literal[True]
    reviewed: Literal[True]
    allow_submit: bool = False
    previous_run: UUID | None = None


class InputBinding(PlanModel):
    field: str
    label: str
    role: str
    value: str


class CasePlan(CaseDraft):
    source: TestCase
    issues: list[str] = Field(default_factory=list)
    bindings: dict[str, InputBinding] = Field(default_factory=dict)
    observation_only: bool = False


class DefectJudgment(PlanModel):
    category: Literal['product', 'script', 'environment', 'unclear']
    severity: Literal['low', 'medium', 'high']
    reason: str = Field(max_length=300)


def field_key(value: str) -> str:
    return re.sub(r'[\s_-]+', '', normalize('NFKC', value).casefold()).strip('*:')


def input_bindings(draft: CaseDraft, case: TestCase, evidence: Evidence, bounds: RangeRule | None):
    """Resolve labelled case data against observed controls before trusting a selector."""
    input_steps = [(index, step) for index, step in enumerate(draft.steps) if step.op in INPUT_OPS]
    if not input_steps and not any(step.action in {'enter', 'select'} for step in case.steps):
        return {}, []
    bindings = {}
    issues = []
    elements = [item for item in evidence.observation.elements
                if SELECTOR.fullmatch(item.locator) and item.role in TEXT_ROLES | SELECT_ROLES]
    counts = Counter(step.selector for _, step in input_steps)
    for selector, count in counts.items():
        if count > 1:
            issues.append(f'{selector} 有重复写入或覆盖，需人工确认。')
    consumed = next((i for i, step in enumerate(draft.steps) if step.op in {'submit', 'click'}), len(draft.steps))
    if input_steps and (input_steps[-1][0] >= consumed or
                        any(step.op == 'navigate' for step in draft.steps[input_steps[0][0]:])):
        issues.append('数据写入与页面导航或消费操作的顺序无法核对，需人工确认。')
    names = set()
    for part in filter(str.strip, re.split(r'[；;，,。\r\n]', case.data)):
        match = re.fullmatch(r'\s*([^=：:]+?)\s*(?:[=：:]|为(?=空))\s*(.*?)\s*', part)
        if not match:
            issues.append('测试数据需逐字段明确填写“字段=值”，待人工确认。')
            continue
        field, value = match.groups()
        key = field_key(field)
        if key in names:
            issues.append(f'“{field}”含多条测试数据，需人工确认。')
            continue
        names.add(key)
        value = re.sub(r'\s*[（(]\s*\d+\s*(?:个\s*)?字符\s*[）)]$', '', value)
        if value[:1] in {'"', "'", '`', '“'} and value[-1:] == {'"': '"', "'": "'", '`': '`', '“': '”'}[value[0]]:
            value = value[1:-1]
        elif value in {'空', '空值', '留空', '（空）', '(空)'}:
            value = ''
        candidates = [item for item in elements if key in {
            field_key(item.label), field_key(item.locator.removeprefix('#').split('=')[-1].rstrip(']')),
        }]
        if len(candidates) != 1 or candidates[0].locator in bindings:
            issues.append(f'“{field}”无法唯一绑定到已观察的 DOM 控件，待人工确认。')
            continue
        control = candidates[0]
        assigned = [step for _, step in input_steps if step.selector == control.locator]
        if not assigned:
            issues.append(f'遗漏必需输入“{field}”对应的操作。')
        elif len(assigned) == 1:
            step = assigned[0]
            roles = SELECT_ROLES if step.op == 'select' else TEXT_ROLES
            if control.role not in roles or (step.op == 'clear') != (not value) or step.value != value:
                issues.append(f'“{field}”的数据、DOM 控件与实际操作不一致。')
        bindings[control.locator] = InputBinding(field=field, value=value, label=control.label, role=control.role)
    if set(counts) - bindings.keys() or not bindings:
        issues.append('存在无法对应测试数据的输入操作，待人工确认。')
    element_ids = {item.id: item.locator for item in elements}
    for step in case.steps:
        if step.action in {'enter', 'select'} and step.element_id and element_ids.get(step.element_id) not in counts:
            issues.append('执行步骤没有保留用例已引用的输入控件。')
    if bounds:
        key = field_key(bounds.field)
        alias = re.sub(r'(?:字符长度|字符数|长度|数量|个数|length|count)$', '', key)
        required = {selector for selector, item in bindings.items() if field_key(item.field) in {key, alias}}
        # A requirement can qualify the field with its form name while the observed control uses just its label.
        form = re.match(r'^(登录|注册)\s*(?:[·：:|—-]|$)', evidence.observation.title)
        if not required and form and alias.startswith(form[1]) and not any(field_key(item.label) in {key, alias} for item in elements):
            label = alias.removeprefix(form[1])
            controls = [item.locator for item in elements if label and field_key(item.label) == label]
            if len(controls) == 1 and controls[0] in bindings and field_key(bindings[controls[0]].field) == label:
                required = set(controls)
        marked = {step.selector for _, step in input_steps if step.op == 'fill' and step.boundary_input}
        if len(required) != 1 or required != marked:
            issues.append(f'边界输入未唯一绑定需求字段“{bounds.field}”，待人工确认。')
    return bindings, issues


def has_structured_checks(case):
    return any(item.value is not None or item.kind in COLLECTION_OPS for item in case.assertions)


def collection_check(item, selector, evidence, case, bindings, quotes):
    collection = next((row for row in evidence.observation.collections if row.element_id == item.element_id), None)
    if not collection or item.kind not in required_collection_ops(quotes):
        raise TaskError('集合断言缺少已观察的逐项结构或对应需求原文。')
    catalog = [row.name for row in collection.items]
    keys = [compact(name).casefold() for name in catalog]
    if len(set(keys)) != len(keys) or not all(keys):
        raise TaskError('页面条目名称无法唯一对应，集合断言需人工核对。')
    names = catalog
    kind = item.kind
    if kind != 'item_fields':
        if len(bindings) != 1 or sum(step.action == 'submit' for step in case.steps) != 1:
            raise TaskError('集合查询须唯一绑定实际输入和一次已确认的提交。')
        query = compact(next(iter(bindings.values())).value).casefold()
        hits = [name for name, key in zip(catalog, keys) if query in key]
        if kind == 'item_set' and query:
            raise TaskError('全量条目断言需要明确的空查询输入。')
        if kind == 'matching_items' and (not query or len(hits) != 1 or query not in keys):
            raise TaskError('查询与已观察条目不能唯一精确对应，匹配规则需人工确认。')
        if kind == 'empty_result' and (not query or hits):
            raise TaskError('查询可能对应已观察条目，无法确认无匹配预期。')
        names = hits if kind == 'matching_items' else [] if kind == 'empty_result' else catalog
    if item.value and (kind not in {'item_set', 'matching_items'} or
                       Counter(compact(name) for name in item.value.split('|')) != Counter(names)):
        raise TaskError('集合断言的具体值与可逐项核对的预期不一致。')
    try:
        prices = quoted_prices(quotes, names)
    except ValueError as error:
        raise TaskError(str(error)) from error
    pairs = [CollectionItem(name=name, price=prices.get(name, '')) for name in names
             if kind != 'item_fields' or name in prices]
    expected = {
        'item_fields': '每行显示名称及有效价格；有需求报价时按名称核对价格',
        'item_set': '全部已观察的条目各出现一次，逐行核对名称',
        'matching_items': '仅显示明确匹配的条目，逐行核对名称',
        'empty_result': '没有条目，且显示无匹配提示；文案无需逐字一致',
    }[kind]
    require_prices = kind != 'empty_result' and 'item_fields' in required_collection_ops(quotes)
    return BrowserCheck(op=kind, selector=selector, expected=expected,
                        collection=CollectionExpectation(items=pairs, require_prices=require_prices))


def confirmed_checks(case, evidence, target, settings):
    elements = {row.id: row.locator for row in evidence.observation.elements}
    quotes = [item.quote for item in evidence.requirements if item.id in case.requirement_ids]
    bindings, _ = input_bindings(CaseDraft(id=case.id, steps=[], assertions=[]), case, evidence, None)
    checks = []
    for item in case.assertions:
        if item.kind in COLLECTION_OPS:
            selector = elements.get(item.element_id, '')
            if not SELECTOR.fullmatch(selector):
                raise TaskError('集合断言没有已观察的唯一结果区域。')
            checks.append(collection_check(item, selector, evidence, case, bindings, quotes))
            continue
        if item.value is None or item.kind == 'state':
            raise TaskError('确认用例中仍有未结构化的预期，需人工核对。')
        op = 'invalid' if item.kind == 'validation' else item.kind
        value = item.value
        if op == 'url':
            selector, value = '', plan_path(target, value, settings)
        else:
            selector = elements.get(item.element_id, '')
            if not SELECTOR.fullmatch(selector):
                raise TaskError('断言未绑定到已观察的唯一页面元素。')
        if op in {'text', 'contains', 'excludes'} and not value or op in {'visible', 'hidden', 'invalid'} and value:
            raise TaskError('断言类型与确认的预期值不一致。')
        checks.append(BrowserCheck(op=op, selector=selector, expected=value))
    return checks


def normalize_plan_paths(draft, target, settings):
    def normalize_value(item, key):
        try:
            value = plan_path(target, getattr(item, key), settings)
        except TaskError:
            return item
        return item.model_copy(update={key: value})

    return draft.model_copy(update={
        'steps': [normalize_value(item, 'value') if item.op == 'navigate' else item for item in draft.steps],
        'assertions': [normalize_value(item, 'expected') if item.op == 'url' else item for item in draft.assertions],
    })


def check_key(check):
    return check.op, check.expected, check.collection.model_dump_json() if check.collection else None


def repair_preserves_assertions(original, repair):
    return len(original.assertions) == len(repair.assertions) and all(
        check_key(new) == check_key(old) and new.timeout_ms <= old.timeout_ms
        for old, new in zip(original.assertions, repair.assertions)
    )


def repair_preserves_scope(original, repair):
    def guarded_actions(item):
        return [(step.op, step.selector, step.value) for step in item.steps if step.op in {'navigate', 'click', 'submit'}]

    return guarded_actions(original) == guarded_actions(repair) and sum(step.op == 'submit' for step in repair.steps) <= sum(
        step.action == 'submit' for step in original.source.steps
    )


def repair_preserves_legacy_targets(original, repair, evidence):
    """A legacy locator correction needs the original design's element reference."""
    locators = {element.id: element.locator for element in evidence.observation.elements}
    observed = set(locators.values())
    if len(original.assertions) != len(repair.assertions):
        return False
    for before, after in zip(original.assertions, repair.assertions, strict=True):
        if before.selector == after.selector:
            continue
        anchors = {locators.get(spec.element_id) for spec in original.source.assertions
                   if spec.kind == before.op and before.expected and before.expected in spec.detail}
        if (before.selector and before.selector in observed) or anchors != {after.selector}:
            return False
    return True


def confirmed_repair(original, repair, evidence):
    return (not repair.issues and repair_preserves_assertions(original, repair) and repair_preserves_scope(original, repair)
            and (has_structured_checks(original.source) or repair_preserves_legacy_targets(original, repair, evidence)))


def compile_reviewed_case(case, evidence, target, settings, observe):
    """Compile exact structured values from the reviewed AI-authored design."""
    elements = {row.id: row.locator for row in evidence.observation.elements}
    empty = CaseDraft(id=case.id, steps=[], assertions=[])
    bindings, _ = input_bindings(empty, case, evidence, None)
    structured = has_structured_checks(case)
    if not structured and not observe:
        return None
    assertions = confirmed_checks(case, evidence, target, settings) if structured else []
    steps = []
    for step in case.steps:
        if step.action == 'navigate':
            path = plan_path(target, step.value or target, settings)
            steps.append(BrowserAction(op='navigate', value=path))
        elif step.action in {'enter', 'select', 'submit', 'click'}:
            selector = elements.get(step.element_id, '')
            if not SELECTOR.fullmatch(selector):
                raise TaskError('操作未绑定到已观察的唯一页面元素。')
            if step.action in {'submit', 'click'}:
                steps.append(BrowserAction(op=step.action, selector=selector))
            else:
                if selector not in bindings:
                    raise TaskError('确认步骤中的输入没有字段和值。')
                binding = bindings[selector]
                op = 'select' if step.action == 'select' else 'fill' if binding.value else 'clear'
                steps.append(BrowserAction(op=op, selector=selector, value=binding.value))
        elif observe and not assertions and step.action in {'inspect', 'assert'} and elements.get(step.element_id):
            steps.append(BrowserAction(op='wait', selector=elements[step.element_id]))
    if case.boundary and not observe:
        rule = next((req.boundary for req in evidence.requirements if req.id == case.boundary.requirement_id), None)
        if rule:
            key = field_key(rule.field)
            alias = re.sub(r'(?:字符长度|字符数|长度|数量|个数|length|count)$', '', key)
            eligible = [step for step in steps if step.op == 'fill' and field_key(bindings[step.selector].field) in {key, alias}]
            if len(eligible) == 1:
                eligible[0].boundary_input = True
    return CaseDraft(id=case.id, steps=steps, assertions=assertions)


def validate_case(draft: CaseDraft, case: TestCase, evidence: Evidence, target, settings, approach='requirements') -> CasePlan:
    issues = []
    observe = approach == 'exploration'
    elements = {row.id: row.locator for row in evidence.observation.elements}
    requirements = {item.id: item for item in evidence.requirements}
    references = [requirements[key] for key in case.requirement_ids if key in requirements]
    sources = {item.id: ' '.join(item.content.split()) for item in evidence.sources}
    if not observe and (not references or case.expected_basis != 'requirement' or len(references) != len(case.requirement_ids)
                        or sources and any(' '.join(item.quote.split()) not in sources.get(item.source_id, '') for item in references)):
        issues.append('缺少完整的需求原文依据。')
    if not draft.assertions and not observe:
        issues.append('缺少有效断言。')
    required_ops = required_collection_ops(item.quote for item in references) if not observe else set()
    actual_ops = {item.op for item in draft.assertions}
    if required_ops & {'item_set', 'matching_items', 'empty_result'}:
        # Other collection requirements are covered by the per-row checks or vacuous for an empty result.
        required_ops.discard('item_fields')
    if required_ops - actual_ops:
        issues.append('集合需求需要逐条目或空结果语义断言，整段文字断言不足以确认。')
    if observe and not draft.steps and not draft.assertions:
        issues.append('缺少可执行的观察步骤或核对项。')
    mutations = [action for action in draft.steps if action.op == 'submit']
    if observe and (mutations or any(step.action == 'submit' for step in case.steps)):
        issues.append('探索模式只记录观察，不提交表单。')
    if len(mutations) > 1:
        issues.append('一个用例最多允许一次表单提交。')
    source_actions = {item.action for item in case.steps}
    if mutations and 'submit' not in source_actions:
        issues.append('确认用例未包含表单提交。')
    for step in case.steps:
        if step.action == 'submit' and step.element_id and (
            not elements.get(step.element_id) or not any(item.selector == elements[step.element_id] for item in mutations)
        ):
            issues.append('提交操作未指向确认用例引用的表单按钮。')
    planned_actions = {item.op for item in draft.steps}
    operations = {'enter': {'fill', 'clear'}, 'select': {'select'}, 'submit': {'submit'}, 'click': {'click'}}
    for source_action, alternatives in operations.items():
        if source_action in source_actions and not planned_actions & alternatives:
            issues.append(f'计划未保留已确认的 {source_action} 操作。')
    for item in [*draft.steps, *draft.assertions]:
        if item.op in {'navigate', 'url'}:
            path = item.value if isinstance(item, BrowserAction) else item.expected
            try:
                relative_url(target, path, settings)
            except TaskError as error:
                issues.append(str(error))
        elif not SELECTOR.fullmatch(item.selector):
            issues.append(f'{item.op} 需要明确的单一元素定位器。')
    for action in draft.steps:
        if MARKUP.search(unquote(action.value)):
            issues.append('执行范围仅限普通功能数据。')
        if action.op in {'fill', 'select'} and (
            not action.value or not re.search(r'(?<![A-Za-z0-9_])' + re.escape(action.value) + r'(?![A-Za-z0-9_])', case.data)
        ):
            issues.append('操作值未在已确认的测试数据中找到。')
        if observe and action.op != 'navigate' and action.selector not in elements.values():
            issues.append('观察操作必须绑定到实际页面证据。')
    evidence_text = ' '.join([case.expected, *(item.detail for item in case.assertions), *(item.quote for item in references)])
    checks = {(item.op, item.expected) for item in draft.assertions}
    changes_page = any(item.op == 'url' and urlsplit(item.expected).path != urlsplit(target).path for item in draft.assertions)
    initial_selectors = {item.locator for item in evidence.observation.elements}
    if changes_page and any(item.op == 'visible' and item.selector in initial_selectors for item in draft.assertions):
        issues.append('跨页可见性断言沿用了入口页定位器，需核对目标页证据。')
    if has_structured_checks(case):
        try:
            expected_checks = confirmed_checks(case, evidence, target, settings)
            if actual_ops & COLLECTION_OPS:
                amounts = {compact(amount) for amount in re.findall(CURRENCY, case.expected, re.I)}
                grounded_amounts = {entry.price for check in expected_checks if check.collection
                                    for entry in check.collection.items if entry.price}
                if amounts - grounded_amounts:
                    issues.append('明确价格预期缺少独立需求原文，需人工核对。')
            if Counter((item.selector, check_key(item)) for item in expected_checks) != Counter(
                    (item.selector, check_key(item)) for item in draft.assertions):
                issues.append('计划未保留已确认的断言类型、控件及预期值。')
        except TaskError as error:
            issues.append(str(error))
        mapped = [(operations[step.action], elements.get(step.element_id, '')) for step in case.steps if step.action in operations]
        performed = [(item.op, item.selector) for item in draft.steps if item.op not in {'wait', 'navigate'}]
        if len(mapped) != len(performed) or any(op not in allowed or not control or selector != control
                                               for (allowed, control), (op, selector) in zip(mapped, performed)):
            issues.append('计划未按原顺序保留已确认的页面操作与控件。')
        approved_paths = []
        for step in case.steps:
            if step.action == 'navigate' and step.value:
                try:
                    path = plan_path(target, step.value, settings)
                    if relative_url(target, path, settings) != target:
                        approved_paths.append(path)
                except TaskError as error:
                    issues.append(str(error))
        actual_paths = []
        for action in draft.steps:
            if action.op == 'navigate':
                try:
                    if relative_url(target, action.value, settings) != target:
                        actual_paths.append(action.value)
                except TaskError:
                    pass
        if approved_paths != actual_paths:
            issues.append('计划未按原顺序保留已确认的站内跳转。')
    else:
        for item in draft.assertions:
            if item.op in COLLECTION_OPS | {'contains', 'excludes'} or item.op in {'text', 'url', 'value'} and (
                not item.expected or item.expected not in evidence_text
            ):
                issues.append(f'{item.op} 的预期没有已确认的文字依据。')
        for message in re.findall(r'[“"]([^”"]+)[”"]', case.expected):
            if ('url' if message.startswith('/') else 'text', message) not in checks:
                issues.append('确认的提示文字缺少精确断言。')
        for path in re.findall(r'(?<![\w:/])(/[a-z][\w/-]*)', case.expected, re.I):
            if ('url', path) not in checks:
                issues.append('确认的目标路径缺少精确 URL 断言。')
    bounds = None
    if case.boundary and not observe:
        rule = requirements.get(case.boundary.requirement_id)
        bounds = rule.boundary if rule else None
        touches = [item for item in draft.steps if item.op == 'fill' and item.boundary_input]
        if not bounds or len(touches) != 1:
            issues.append('边界用例需要明确区间和唯一的实际输入步骤。')
        else:
            value = touches[0].value
            observed = len(value) if bounds.unit == '字符' else int(value) if value.isascii() and value.isdecimal() else None
            if observed != case.boundary.value or (
                (bounds.minimum <= case.boundary.value <= bounds.maximum) != case.boundary.expected_allowed
            ):
                issues.append('实际操作值或预期方向与结构化边界不一致。')
    elif case.type == 'boundary' and not observe:
        issues.append('边界用例缺少结构化边界值。')
    bindings, binding_issues = input_bindings(draft, case, evidence, bounds)
    return CasePlan(**draft.model_dump(), source=case, bindings=bindings,
                    issues=list(dict.fromkeys([*issues, *binding_issues])), observation_only=observe)


def summarize(rows):
    counts = {status: sum(row['status'] == status for row in rows) for status in CASE_STATES}
    observed = sum(row['status'] == 'observed' for row in rows)
    if observed:
        counts['observed'] = observed
    return counts


class Blocked(TaskError):
    pass


def check_network(boundary):
    if boundary.denial:
        raise Blocked(boundary.denial['reason'])
    if boundary.issue:
        raise TaskError(boundary.issue)


async def verify_control(locator, binding, timeout):
    info = await locator.evaluate("""el => ({
        role: el.getAttribute('role') || (el.tagName === 'INPUT' ? el.type : el.tagName.toLowerCase()),
        label: (el.getAttribute('aria-label') || el.labels?.[0]?.innerText || el.innerText ||
                el.getAttribute('placeholder') || '').trim().slice(0, 160)
    })""", timeout=timeout)
    if info['role'] != binding.role or field_key(info['label']) != field_key(binding.label):
        raise Blocked(f'实际页面控件与“{binding.field}”的 DOM 证据不一致，待人工确认。')


async def verify_inputs(page, bindings):
    for selector, binding in bindings.items():
        locator = page.locator(selector)
        await verify_control(locator, binding, 800)
        if binding.role in SELECT_ROLES:
            actual = await locator.locator('option:checked').inner_text(timeout=800)
        else:
            actual = await locator.input_value(timeout=800)
        if actual != binding.value:
            raise Blocked(f'“{binding.field}”的实际输入在后续操作中发生变化，待人工确认。')


async def checked_target(page, boundary, path):
    check_network(boundary)
    url = relative_url(boundary.target, path, boundary.settings) if path else boundary.target
    response = await page.goto(url, wait_until='load', timeout=6500)
    check_network(boundary)
    if response and response.status >= 400:
        raise TaskError(f'目标页面返回 HTTP {response.status}。')
    boundary.same_origin(page.url)


async def perform(page, boundary, action: BrowserAction, bindings, observation_only=False):
    check_network(boundary)
    timeout = action.timeout_ms
    if action.op == 'navigate':
        return await checked_target(page, boundary, action.value)
    locator = page.locator(action.selector)
    await locator.wait_for(state='visible', timeout=timeout)
    check_network(boundary)
    if action.op == 'wait':
        return '元素已可见'
    if action.op in {'fill', 'clear', 'select'}:
        await verify_control(locator, bindings[action.selector], timeout)
        check_network(boundary)
        if action.op == 'select':
            await locator.select_option(label=action.value, timeout=timeout)
            actual = await locator.locator('option:checked').inner_text(timeout=timeout)
            expected = action.value
        else:
            expected = action.value if action.op == 'fill' else ''
            await locator.fill(expected, timeout=timeout)
            actual = await locator.input_value(timeout=timeout)
        if actual != expected:
            raise Blocked(f'实际输入未达到计划值，计划长度 {len(expected)}，页面实际长度 {len(actual)}。')
        return f'已校对实际输入（长度 {len(actual)}）'
    element = await locator.evaluate("""el => ({
        label: el.innerText || el.getAttribute('aria-label') || el.value || '',
        form: el.form?.action, method: el.form?.method,
        type: el.type, tag: el.tagName, href: el.tagName === 'A' ? el.href : '',
        override: el.hasAttribute('formaction') || el.hasAttribute('formmethod')
    })""", timeout=timeout)
    if SIDE_EFFECT_LABEL.search(element['label']) or DENIED_WORDS.search(element['label']):
        raise Blocked('已阻止具有高风险业务副作用的操作。')
    if observation_only and (action.op != 'click' or not element['href']):
        raise Blocked('探索模式仅点击已观察的站内链接。')
    submits = element['form'] and element['type'] in {'submit', 'image'}
    if action.op == 'submit':
        if not submits or element['override']:
            raise Blocked('提交步骤需要明确且无覆盖属性的表单按钮。')
        try:
            boundary.arm(element['method'], element['form'])
        except TaskError as error:
            raise Blocked(str(error)) from None
    elif submits:
        raise Blocked('表单按钮需要独立的授权提交步骤。')
    elif element['href']:
        boundary.same_origin(element['href'])
    elif element['tag'] not in {'BUTTON', 'INPUT'} or element['type'] != 'button':
        raise Blocked('点击只支持已定位的站内链接和普通按钮。')
    try:
        await locator.click(timeout=timeout)
        if action.op == 'submit':
            await page.wait_for_load_state('load', timeout=timeout)
            if boundary.armed is not None:
                raise Blocked('未观察到授权表单请求，可能被前端校验拦截。')
    finally:
        boundary.armed = None
    check_network(boundary)
    boundary.same_origin(page.url)
    return '已执行浏览器操作'


async def check_result(page, boundary, check: BrowserCheck):
    from playwright.async_api import expect

    check_network(boundary)
    subject = page.locator(check.selector) if check.selector else None
    if check.op in COLLECTION_OPS:
        if check.collection is None:
            raise TaskError('集合断言缺少结构化预期。')
        await subject.wait_for(state='attached', timeout=check.timeout_ms)
        deadline = monotonic() + check.timeout_ms / 1000
        while True:
            check_network(boundary)
            raw = await subject.evaluate(COLLECTION_JS, timeout=600)
            complete, items, notices = decode_collection(raw)
            passed, reason = assess_collection(check.op, check.collection, complete, items, notices)
            check_network(boundary)
            if passed or monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        actual = '；'.join(f'{item.name or "缺少名称"} · {item.price or "缺少有效价格"}' for item in items)
        actual = '；'.join(part for part in (actual, *notices, reason) if part)
        return {'op': check.op, 'selector': check.selector, 'expected': check.expected, 'actual': actual[:420],
                'passed': passed, 'collection': check.collection.model_dump(),
                'collection_actual': {'complete': complete, 'items': [item.model_dump() for item in items], 'notices': notices}}
    if check.op in {'text', 'contains', 'excludes', 'value', 'invalid'}:
        await subject.wait_for(state='attached', timeout=check.timeout_ms)
    expected = check.expected
    try:
        if check.op == 'url':
            await expect(page).to_have_url(relative_url(boundary.target, expected, boundary.settings), timeout=check.timeout_ms)
        elif check.op == 'text':
            await expect(subject).to_have_text(expected, timeout=check.timeout_ms)
        elif check.op == 'contains':
            await expect(subject).to_contain_text(expected, timeout=check.timeout_ms)
        elif check.op == 'excludes':
            await expect(subject).not_to_contain_text(expected, timeout=check.timeout_ms)
        elif check.op == 'value':
            await expect(subject).to_have_value(expected, timeout=check.timeout_ms)
        elif check.op == 'visible':
            await expect(subject).to_be_visible(timeout=check.timeout_ms)
        elif check.op == 'hidden':
            await expect(subject).to_be_hidden(timeout=check.timeout_ms)
        elif check.op == 'invalid':
            await expect(subject.locator('css=:scope:invalid')).to_have_count(1, timeout=check.timeout_ms)
        passed = True
    except AssertionError:
        passed = False
    check_network(boundary)
    if check.op == 'url':
        parts = urlsplit(page.url)
        actual = parts.path + ('?' + parts.query if parts.query else '') + ('#' + parts.fragment if parts.fragment else '')
    elif check.op in {'text', 'contains', 'excludes'}:
        actual = await subject.inner_text(timeout=600)
    elif check.op == 'value':
        actual = await subject.input_value(timeout=600)
    elif check.op == 'invalid':
        expected, actual = 'invalid', 'invalid' if await subject.evaluate('el => !el.validity.valid') else 'valid'
    else:
        expected, actual = check.op, 'visible' if await subject.is_visible() else 'hidden'
    check_network(boundary)
    result = {'op': check.op, 'selector': check.selector, 'expected': expected, 'actual': actual[:420], 'passed': passed}
    if len(actual) > 420:
        result['actual_truncated'] = True
    return result


async def run_case(browser, settings, target, case, allow_submit, log, capture):
    started = monotonic()
    row = {'id': case.id, 'title': case.source.title, 'status': 'skipped', 'reason': '', 'steps': [], 'checks': [],
           'url': '', 'screenshots': [], 'requirement_ids': case.source.requirement_ids}
    observe = case.observation_only
    if case.issues or (not case.assertions and not observe) or (
        (not allow_submit or observe) and any(step.op == 'submit' for step in case.steps)
    ):
        row['reason'] = '；'.join(case.issues) or ('缺少有效断言。' if not case.assertions else '本次未授权表单提交。')
        row['elapsed_ms'] = 0
        return row
    expected_inputs = Counter(step.selector for step in case.steps if step.op in INPUT_OPS)
    if (expected_inputs != Counter(case.bindings.keys()) or
            any(step.value != case.bindings[step.selector].value for step in case.steps if step.op in INPUT_OPS)):
        row.update(reason='缺少可核对的字段绑定，请重新导出或人工修订计划。', elapsed_ms=0)
        return row
    from playwright.async_api import Error, TimeoutError as BrowserTimeout

    async with guarded_page(browser, settings, target, allow_submit and not observe) as (page, boundary):
        async def step(index, action):
            boundary.phase = action.op
            entry = {'index': index, 'op': action.op, 'selector': action.selector, 'status': 'running'}
            row['steps'].append(entry)
            await log(case.id, entry)
            try:
                if action.op in {'submit', 'click'}:
                    check_network(boundary)
                    await verify_inputs(page, case.bindings)
                entry['actual'] = await perform(page, boundary, action, case.bindings, observe)
                check_network(boundary)
            except Exception as error:
                entry['status'] = 'blocked' if boundary.denial or isinstance(error, Blocked) else 'error'
                await log(case.id, entry)
                raise
            entry['status'] = 'done'
            await log(case.id, entry)

        async def shot():
            try:
                row['screenshots'].append(await capture(await page.screenshot(timeout=2000)))
            except Error:
                pass

        try:
            async with asyncio.timeout(38):
                initial = {'index': 0, 'op': 'open', 'status': 'running'}
                row['steps'].append(initial)
                await log(case.id, initial)
                await checked_target(page, boundary, '')
                initial['status'] = 'done'
                await log(case.id, initial)
                for index, action in enumerate(case.steps, 1):
                    await step(index, action)
                    if index == 1:
                        await shot()
                boundary.phase = 'assert'
                if not any(action.op in {'click', 'submit'} for action in case.steps):
                    await verify_inputs(page, case.bindings)
                for assertion in case.assertions:
                    result = await check_result(page, boundary, assertion)
                    row['checks'].append(result)
                    await log(case.id, {'op': 'assert', 'status': 'done' if result['passed'] else 'failed', **result})
                    if not result['passed']:
                        break
                boundary.phase = 'final'
                check_network(boundary)
                await page.wait_for_load_state('networkidle', timeout=1600)
                check_network(boundary)
                if observe:
                    row.update(status='observed', reason='仅记录页面观察，不判定功能通过。',
                               observation=(await page.locator('body').inner_text(timeout=1000))[:420])
                    check_network(boundary)
                else:
                    row['status'] = 'passed' if all(item['passed'] for item in row['checks']) else 'failed'
        except Blocked as error:
            row.update(status='skipped', reason=str(error))
        except (BrowserTimeout, TimeoutError):
            row.update(status='error', reason='步骤或元素等待超时。')
        except (Error, TaskError) as error:
            row.update(status='error', reason=boundary.issue or (str(error) if isinstance(error, TaskError) else '浏览器或定位器执行失败。'))
        finally:
            for item in row['steps']:
                if item['status'] == 'running':
                    item['status'] = 'blocked' if boundary.denial else 'error'
                    await log(case.id, item)
            row['url'] = page.url
            await shot()
    if boundary.denial:
        row.update(status='skipped', reason=boundary.denial['reason'], network_block=boundary.denial)
        await log(case.id, {'op': 'network', 'status': 'blocked', **boundary.denial})
    row['elapsed_ms'] = round((monotonic() - started) * 1000)
    return row


def pytest_script(target, cases):
    payload = json.dumps([case.model_dump(mode='json') for case in cases], ensure_ascii=True, indent=2)
    return (
        '# Generated from the reviewed Spec2QA plan. Run in the Spec2QA Python environment.\n'
        'import asyncio\nimport json\nimport os\n\nimport pytest\n'
        'from agentflow.qa_execution import execute_exported\n\n'
        f'TARGET = {target!r}\nCASES = json.loads({payload!r})\n\n'
        '@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])\n'
        'def test_reviewed_browser_case(case):\n'
        '    assert os.environ.get("SPEC2QA_AUTHORIZED") == "1", "Confirm scope with SPEC2QA_AUTHORIZED=1"\n'
        '    result = asyncio.run(execute_exported(TARGET, case, os.environ.get("SPEC2QA_FORMS") == "1"))\n'
        '    if result["status"] in {"skipped", "observed"}:\n'
        '        pytest.skip(result["reason"])\n'
        '    assert result["status"] == "passed", result\n'
    )


async def execute_exported(target, case, allow_submit):
    from playwright.async_api import async_playwright

    from agentflow.settings import Settings

    settings = Settings()
    target = authorized_url(target, settings)

    async def log(*_):
        pass

    async def capture(_):
        return None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, executable_path=settings.browser_executable_path, args=LAUNCH_ARGS)
        try:
            return await run_case(browser, settings, target, CasePlan.model_validate(case), allow_submit, log, capture)
        finally:
            await browser.close()
