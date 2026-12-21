import re
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, Field

from agentflow.knowledge import KnowledgeService
from agentflow.rag_schema import CitedClaim
from agentflow.research_schema import Source, Verification

UNKNOWN = '无法依据现有资料确认。'
NUMBER = re.compile(r'\d+(?:\.\d+)?')
UNIT_WORD = r'工作日|自然日|百分点|人民币|万元|美元|公斤|千克|公里|平方米|小时|分钟|人次|天|日|晚|夜|元|人|次|月|周|年|件|吨|米|%'
UNIT = re.compile(UNIT_WORD)
UNIT_AFTER = re.compile(rf'^(?:[；;]单位[:：])?个?({UNIT_WORD})((?:(?:/|每)(?:{UNIT_WORD})){{0,3}})')
UNIT_BEFORE = re.compile(rf'((?:每(?:{UNIT_WORD})){{1,3}})(?:的|最高|上限|额度|不超过|为|是|限额)*$')
UNIT_ALIASES = {'日': '天', '夜': '晚', '人民币': '元', '千克': '公斤'}
NEGATION = re.compile(r'不(?:享有|享受|适用|提供|允许|可以|具有|批准|应|必|受|得(?!超过|高于|低于|少于|多于))|无[须需权]|禁止|并非|不是|未获')


class EvidenceReview(BaseModel):
    supported_claims: list[int] = Field(max_length=20)
    complete: bool
    missing: list[str] = Field(default_factory=list, max_length=8)


async def retrieve_sources(knowledge: KnowledgeService, base_id: UUID, doc_id: UUID | None,
                           queries: list[str], redact: Callable[[str], str]) -> list[Source]:
    rows = await knowledge.retrieve(base_id, doc_id, queries)
    now = datetime.now(UTC)
    result = []
    for index, (chunk, score) in enumerate(rows, 1):
        meta = chunk.metadata
        result.append(Source(
            id=f'K{index}', kind='knowledge', url='', title=redact(meta['filename']),
            summary=redact(chunk.page_content), queried_at=now, score=round(score, 4),
            knowledge_base_id=meta['knowledge_base_id'], document_id=meta['document_id'], chunk_id=meta['chunk_id'],
            locator=redact(meta['locator']), heading=redact(meta.get('heading', '')) or None,
            page=meta.get('page'), paragraph=meta.get('paragraph'), worksheet=meta.get('worksheet'), row=meta.get('row'),
        ))
    return result


def compact(text: str) -> str:
    return ''.join(text.split()).casefold()


def numbers(text: str) -> set[str]:
    return set(NUMBER.findall(text.replace(',', '').replace('，', '')))


def unit_signature(text: str) -> tuple[str, ...]:
    return tuple(UNIT_ALIASES.get(word, word) for word in UNIT.findall(text))


def numeric_units(text: str) -> dict[str, set[tuple[str, ...]]]:
    text = compact(text).replace('／', '/').replace('％', '%')
    text = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', text)
    quantities: dict[str, set[tuple[str, ...]]] = {}
    for number in NUMBER.finditer(text):
        after = UNIT_AFTER.match(text[number.end():])
        if not after:
            continue
        signature = unit_signature(after[0].removeprefix('；单位：').removeprefix(';单位:'))
        if not after[2] and signature[0] in ('元', '万元', '美元'):
            if before := UNIT_BEFORE.search(text[:number.start()]):
                signature += unit_signature(before[1])
        quantities.setdefault(number[0], set()).add(signature)
    return quantities


def preserves_units(claim: CitedClaim, evidence: str) -> bool:
    available = numeric_units(evidence)
    claimed = numeric_units(claim.text)
    if claim.unit and claim.value is not None and (declared := unit_signature(claim.unit)):
        value_numbers = numbers(str(claim.value))
        if len(value_numbers) == 1:
            claimed.setdefault(next(iter(value_numbers)), set()).add(declared)
    return all(units <= available.get(value, set()) for value, units in claimed.items())


def polarity_conflict(text: str, quotes: list[str]) -> bool:
    clauses = [clause for quote in quotes for clause in re.split(r'[。！？；;\n]', compact(quote)) if clause]
    text = compact(text).strip('。！？；;')
    if text in clauses:
        return False
    return all(bool(NEGATION.search(clause)) != bool(NEGATION.search(text)) for clause in clauses)


def validate_knowledge(check: Verification, sources: list[Source]) -> Verification:
    by_id = {source.id: compact(source.summary) for source in sources}
    claims = []
    for claim in check.claims if check.status != 'unverified' else []:
        if any(len(compact(ref.quote)) < 4 or compact(ref.quote) not in by_id.get(ref.source_id, '')
               for ref in claim.citations):
            continue
        quotes = [ref.quote for ref in claim.citations]
        evidence = '\n'.join(quotes)
        value = claim.value if claim.value is not None else ''
        if not numbers(f'{claim.text} {claim.label} {value}') <= numbers(evidence):
            continue
        if not preserves_units(claim, evidence) or polarity_conflict(claim.text, quotes):
            continue
        claims.append(claim)
    status = 'unverified' if not claims else 'partial' if len(claims) < len(check.claims) else check.status
    issues = check.issues
    if len(claims) < len(check.claims):
        issues = [*issues, '引用、数字、单位或语义方向无法与原文对应的结论已标记为未核实。'][:12]
    return check.model_copy(update={'status': status, 'summary': UNKNOWN if not claims else '已核对保留结论的原文引用。',
                                    'claims': claims, 'issues': issues, 'findings': [], 'actions': [], 'conclusions': [],
                                    'supplement_query': '', 'supplement_repositories': []})


def complete_table_limit(check: Verification, sources: list[Source], prompt: str) -> Verification:
    """Propose a missing explicit tabular limit from one unambiguous retrieved row."""
    if not re.search(r'上限|金额|多少|限额', prompt):
        return check
    request = compact(prompt)
    matches = {}
    for source in sources:
        if source.row is None or len(source.summary) > 450:
            continue
        fields = dict(re.findall(r'(?:^|；)\s*([^；：]+)：\s*([^；]+)', source.summary))
        region, item, amount, unit = (fields.get(key, '').strip() for key in ('地区', '费用项目', '上限', '单位'))
        if (not region or not item or compact(item.removesuffix('费')) not in request
                or not NUMBER.fullmatch(amount) or not re.fullmatch(r'(?:元|美元|万元)(?:/[\u4e00-\u9fff]+){1,3}', unit)):
            continue
        matches.setdefault(compact(item), {}).setdefault((region, item, amount, unit), source)
    additions = []
    for alternatives in matches.values():
        if len(alternatives) != 1:
            continue
        (region, item, amount, unit), source = next(iter(alternatives.items()))
        if any(compact(item) in compact(claim.text) and unit_signature(unit) in numeric_units(claim.text).get(amount, set())
               and any(ref.source_id == source.id for ref in claim.citations) for claim in check.claims):
            continue
        additions.append(CitedClaim(text=f'{region}{item}上限为{amount}{unit}。', label=item + '上限',
                                    value=amount, unit=unit, citations=[{'source_id': source.id, 'quote': source.summary}]))
    if not additions:
        return check
    # Completeness will still be judged independently against the original request.
    candidate = check.model_copy(update={'status': 'verified', 'claims': [*check.claims, *additions][:20]})
    return validate_knowledge(candidate, sources)


def apply_evidence_review(check: Verification, review: EvidenceReview | None) -> Verification:
    if review is None:
        return check.model_copy(update={'status': 'unverified', 'claims': [], 'summary': UNKNOWN,
                                        'issues': [*check.issues[:11], '语义核验未完成，无法确认候选结论。']})
    supported = set(review.supported_claims)
    claims = [claim for index, claim in enumerate(check.claims, 1) if index in supported]
    incomplete = check.status != 'verified' or not review.complete or bool(review.missing) or len(claims) != len(check.claims)
    issues = [*check.issues, *(item[:180] for item in review.missing if item.strip())]
    if len(claims) != len(check.claims):
        issues.append('语义与所引原文不一致或依据不足的结论已标记为未核实。')
    if not review.complete and not review.missing:
        issues.append('现有结论无法覆盖任务的全部请求。')
    return check.model_copy(update={'claims': claims, 'issues': list(dict.fromkeys(issues))[:12],
                                    'status': 'unverified' if not claims else 'partial' if incomplete else 'verified',
                                    'summary': check.summary if claims else UNKNOWN})


def knowledge_answer(check: Verification) -> str:
    if not check.claims:
        return UNKNOWN
    lines = [f'{claim.text} ' + ' '.join(f'[{identifier}]' for identifier in dict.fromkeys(ref.source_id for ref in claim.citations))
             for claim in check.claims]
    if check.status == 'partial':
        lines.append('其余问题无法依据现有资料确认。')
    return '\n'.join(lines)
