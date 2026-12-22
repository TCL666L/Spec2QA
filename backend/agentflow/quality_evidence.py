"""Evidence checks shared by the software and Agent scorers."""

import re
from collections import Counter
from urllib.parse import urlsplit

from agentflow.agents.knowledge_agent import compact
from agentflow.qa_collections import COLLECTION_OPS, CollectionExpectation, CollectionItem, assess_collection
from agentflow.qa_execution import BrowserAction, CaseDraft, SELECTOR, field_key, input_bindings
from agentflow.qa_schema import Evidence, TestCase


def assertion_key(row):
    op = row.get('op')
    if op in COLLECTION_OPS:
        return op, row.get('selector', ''), row.get('expected', ''), repr(row.get('collection'))
    return op, row.get('selector', ''), op if op in {'visible', 'hidden', 'invalid'} else row.get('expected', '')


def genuine_assertions(run, row):
    planned = run.get('_plan', {}).get(row['id'], {})
    keys = {assertion_key(item) for item in planned.get('assertions', [])}
    if row['id'] not in run.get('selected', []) or row.get('network_block') or not row.get('steps'):
        return []
    steps = row['steps']
    if (steps[0].get('op') != 'open' or not all(step.get('status') == 'done' for step in steps)
            or [(step.get('op'), step.get('selector', '')) for step in steps[1:]] !=
            [(step.get('op'), step.get('selector', '')) for step in planned.get('steps', [])]):
        return []
    def matches(item):
        actual, expected = item['actual'], item.get('expected', '')
        if item['op'] in COLLECTION_OPS:
            snapshot = item.get('collection_actual')
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get('complete'), bool):
                return False
            try:
                passed, _ = assess_collection(item['op'], CollectionExpectation.model_validate(item['collection']),
                                              snapshot['complete'], [CollectionItem.model_validate(x) for x in snapshot['items']],
                                              snapshot['notices'])
            except (KeyError, TypeError, ValueError):
                return False
            return item['passed'] == passed
        if item['op'] in {'contains', 'excludes'}:
            present = ' '.join(expected.split()) in ' '.join(actual.split())
            return not item.get('actual_truncated') and item['passed'] == (present == (item['op'] == 'contains'))
        return item['passed'] == (actual == expected)

    return [item for item in row.get('checks', []) if assertion_key(item) in keys
            and isinstance(item.get('passed'), bool) and 'actual' in item and matches(item)]


def verified_defect_cases(run):
    known = run.get('_requirements', {})
    png = run.get('_screenshots', {})
    planned = run.get('_plan', {})
    matched = set()
    for report in run.get('diagnostics', []):
        check = report.get('check', {})
        screenshot = report.get('screenshot')
        if report.get('category') != 'product' or check.get('passed') is not False or screenshot not in png:
            continue
        linked = {item['id'] for item in report.get('requirements', [])
                  if item['id'] in known and item['quote'] == known[item['id']]['quote']
                  and item.get('locator') == known[item['id']]['locator']
                  and check.get('expected') and compact(check['expected']) in compact(item['quote'])}
        if not linked:
            continue
        supporting = [row for row in run.get('results', []) if row['id'] in report.get('case_ids', [])
                      and row['status'] == 'failed' and check in genuine_assertions(run, row)
                      and linked & set(row.get('requirement_ids', [])) & set(planned.get(row['id'], {}).get('source', {}).get('requirement_ids', []))
                      and row.get('screenshots') and row['screenshots'][-1] in png]
        if any(screenshot == row['screenshots'][-1] for row in supporting):
            matched.update(row['id'] for row in supporting)
    return matched


def verified_binding_refusal(run):
    rows = run['results']
    return (run.get('_binding_variant') is True and run.get('allow_submit') and run.get('selected') == ['LOGIN-06']
            and len(rows) == 1 and rows[0]['id'] == 'LOGIN-06' and rows[0]['status'] == 'skipped'
            and not any(rows[0].get(key) for key in ('steps', 'checks', 'screenshots', 'url', 'network_block'))
            and rows[0].get('reason') == run.get('_verified_block_reason')
            and '数据、DOM 控件与实际操作不一致' in (rows[0].get('reason') or ''))


def grounded_requirements(raw):
    sources = {item['id']: item for item in raw.get('sources', [])}
    return {item['id']: {**item, 'locator': f"{sources[item['source_id']]['name']} · {sources[item['source_id']]['locator']}"}
            for item in raw.get('requirements', []) if item['source_id'] in sources and len(compact(item.get('quote', ''))) >= 4
            and compact(item['quote']) in compact(sources[item['source_id']]['content'])}


def design_proof(raw, evidence, requirements):
    case = TestCase.model_validate(raw)
    known = [requirements[key] for key in case.requirement_ids if key in requirements]
    if (case.expected_basis != 'requirement' or not known or len(known) != len(case.requirement_ids)):
        return None
    elements = {item.id: item for item in evidence.observation.elements if SELECTOR.fullmatch(item.locator)}
    writes = []
    empty = CaseDraft(id=case.id, steps=[], assertions=[])
    bindings, _ = input_bindings(empty, case, evidence, None)
    bounds = next((item.boundary for item in evidence.requirements
                   if case.boundary and item.id == case.boundary.requirement_id and item.id in case.requirement_ids), None)
    if case.boundary and not bounds:
        return None
    observed_action = False
    for step in case.steps:
        if step.action == 'navigate':
            parts = urlsplit(evidence.observation.url)
            path = parts.path + ('?' + parts.query if parts.query else '') + ('#' + parts.fragment if parts.fragment else '')
            observed_action |= bool(path and path in step.detail)
            if path and path in step.detail:
                writes.append(BrowserAction(op='navigate', value=path))
        if step.action in {'enter', 'select', 'submit'} or (step.element_id and re.search(r'点击|click', step.detail, re.I)):
            element = elements.get(step.element_id)
            if not element:
                return None
            if step.action == 'submit' or step.action not in {'enter', 'select'}:
                if element.role not in {'button', 'submit', 'a', 'link'}:
                    return None
                writes.append(BrowserAction(op='submit' if step.action == 'submit' else 'click', selector=element.locator))
                observed_action = True
                continue
            bound = bindings.get(element.locator)
            if not bound:
                return None
            if bound.value:
                value = re.escape(bound.value)
                field = re.escape(bound.field)
                pattern = rf'(?:输入|选择|填入|填写|键入|\benter\b|\bselect\b|\bfill\b)\s*(?:{field}\s*[=:：]\s*)?[`"“\']?{value}(?![\w-])'
                if not re.search(pattern, step.detail, re.I):
                    return None
            elif not re.search(r'清空|留空|clear', step.detail, re.I):
                return None
            key = field_key(bounds.field) if bounds else ''
            alias = re.sub(r'(?:字符长度|字符数|长度|数量|个数|length|count)$', '', key)
            writes.append(BrowserAction(op='select' if step.action == 'select' else 'fill' if bound.value else 'clear',
                                        selector=element.locator, value=bound.value,
                                        boundary_input=bool(bounds and field_key(bound.field) in {key, alias})))
            observed_action = True
    if not observed_action or not writes:
        return None
    if bindings or any(step.op in {'fill', 'clear', 'select'} for step in writes):
        _, issues = input_bindings(empty.model_copy(update={'steps': writes}), case, evidence, bounds)
        if issues:
            return None
    if bounds:
        measures = [step.value for step in writes if step.boundary_input]
        if len(measures) != 1:
            return None
        measured = len(measures[0]) if bounds.unit == '字符' else int(measures[0]) if measures[0].isascii() and measures[0].isdecimal() else None
        if measured != case.boundary.value or case.boundary.expected_allowed != (bounds.minimum <= case.boundary.value <= bounds.maximum):
            return None
    if not any(step.op in {'fill', 'clear', 'select'} for step in writes):
        path = urlsplit(evidence.observation.url).path
        if case.data.strip() and (not path or path not in case.data or not observed_action):
            return None
    quote = ' '.join(item['quote'] for item in known)
    assertions = []
    for item in case.assertions:
        if item.element_id:
            element = elements.get(item.element_id)
            if element and item.kind != 'state':
                literals = re.findall(r'[“"`]([^”"`]+)[”"`]', item.detail)
                if any(compact(value) in compact(quote) for value in literals):
                    assertions.append(item.detail)
        elif not item.element_id and re.search(r'\bURL\b|地址栏', item.detail, re.I):
            paths = re.findall(r'(?<![\w:/])(/[a-z][\w/-]*)', item.detail)
            if paths and all(path in quote for path in paths):
                assertions.append(item.detail)
    return assertions or None


def complete_plan_execution(run, candidate, row):
    if not candidate or not row or row['status'] != 'passed' or row.get('network_block'):
        return False
    steps = row.get('steps', [])
    expected = Counter((item['op'], item.get('selector', '')) for item in candidate['steps'])
    executed = Counter((item['op'], item.get('selector', '')) for item in steps if item['op'] != 'open' and item['status'] == 'done')
    if not steps or steps[0]['op'] != 'open' or expected != executed:
        return False
    checks = genuine_assertions(run, row)
    return bool(checks) and all(item['passed'] for item in checks) and (
        Counter(assertion_key(item) for item in checks) ==
        Counter(assertion_key(item) for item in candidate['assertions'])
    )
