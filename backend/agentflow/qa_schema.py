from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentflow.qa_collections import CollectionEvidence


class QAInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    target: str = Field(min_length=8, max_length=600)
    prompt: str = Field(min_length=4, max_length=4000)
    approach: Literal['exploration', 'requirements']
    scope: list[Literal['interface', 'forms', 'navigation']] = Field(min_length=1, max_length=3)
    authorized: Literal[True]
    dynamic: bool = False
    knowledge_base_id: UUID | None = None
    document_id: UUID | None = None

    @model_validator(mode='after')
    def validate_scope(self):
        if self.document_id and not self.knowledge_base_id:
            raise ValueError('请选择文档所属知识库。')
        if self.approach == 'exploration' and self.knowledge_base_id:
            raise ValueError('探索模式不使用需求知识库。')
        return self


class ClaimSource(BaseModel):
    id: str
    name: str
    locator: str
    content: str


class RangeRule(BaseModel):
    field: str = Field(max_length=60)
    minimum: int = Field(ge=0, le=100000)
    maximum: int = Field(ge=0, le=100000)
    unit: Literal['字符', '个']


class Requirement(BaseModel):
    id: str = Field(default='', max_length=20)
    title: str = Field(min_length=2, max_length=100)
    rule: str = Field(min_length=3, max_length=350)
    source_id: str = Field(max_length=25)
    quote: str = Field(min_length=4, max_length=420)
    boundary: RangeRule | None = None


class RequirementDraft(BaseModel):
    requirements: list[Requirement] = Field(max_length=10)
    ambiguities: list[str] = Field(default_factory=list, max_length=10)


class EvidenceElement(BaseModel):
    id: str
    role: str
    label: str
    locator: str


class Observation(BaseModel):
    url: str
    status: int
    title: str = ''
    excerpt: str = ''
    elements: list[EvidenceElement] = Field(default_factory=list)
    collections: list[CollectionEvidence] = Field(default_factory=list)
    screenshot_step: int | None = None
    agent_summary: str = ''
    error: str | None = None


class Step(BaseModel):
    action: Literal['navigate', 'inspect', 'enter', 'select', 'submit', 'click', 'assert']
    detail: str = Field(min_length=2, max_length=260)
    element_id: str = Field(default='', max_length=25)
    value: str | None = Field(default=None, max_length=260)


class Expectation(BaseModel):
    kind: Literal['visible', 'hidden', 'text', 'contains', 'excludes', 'url', 'value', 'validation', 'state',
                  'item_fields', 'item_set', 'matching_items', 'empty_result']
    detail: str = Field(min_length=2, max_length=300)
    element_id: str = Field(default='', max_length=25)
    value: str | None = Field(default=None, max_length=300)


class BoundaryCheck(BaseModel):
    requirement_id: str = Field(default='', max_length=20)
    value: int = Field(ge=0, le=100001)
    expected_allowed: bool


class TestCase(BaseModel):
    id: str = Field(default='', max_length=30)
    requirement_ids: list[str] = Field(default_factory=list, max_length=6)
    module: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=3, max_length=130)
    type: Literal['normal', 'negative', 'equivalence', 'boundary', 'required', 'rule', 'combination']
    priority: Literal['P0', 'P1', 'P2']
    preconditions: str = Field(max_length=240)
    data: str = Field(max_length=280)
    steps: list[Step] = Field(min_length=1, max_length=8)
    expected: str = Field(min_length=3, max_length=420)
    assertions: list[Expectation] = Field(min_length=1, max_length=5)
    automation_ready: bool = False
    questions: list[str] = Field(default_factory=list, max_length=6)
    boundary: BoundaryCheck | None = None
    expected_basis: Literal['requirement', 'assumption'] = 'assumption'


class TestPoint(BaseModel):
    title: str = Field(min_length=2, max_length=150)
    requirement_ids: list[str] = Field(default_factory=list, max_length=6)


class Design(BaseModel):
    plan: str = Field(max_length=950)
    points: list[TestPoint] = Field(max_length=16)
    cases: list[TestCase] = Field(max_length=24)


class Finding(BaseModel):
    code: Literal['reference', 'coverage', 'boundary', 'duplicate', 'steps', 'assumption', 'expected', 'requirement',
                  'scope', 'consistency', 'unconfirmed']
    detail: str = Field(max_length=350)
    case_id: str = Field(default='', max_length=30)


class SemanticReview(BaseModel):
    verdict: Literal['acceptable', 'revise', 'human_review']
    reason: str = Field(max_length=600)
    findings: list[Finding] = Field(max_length=15)


class ReviewResult(BaseModel):
    verdict: Literal['acceptable', 'revise', 'human_review']
    findings: list[Finding]
    covered: int
    requirement_count: int
    semantic: SemanticReview | None = None


class Revision(BaseModel):
    design: Design
    review: ReviewResult


class Evidence(BaseModel):
    requirements: list[Requirement]
    ambiguities: list[str]
    sources: list[ClaimSource]
    observation: Observation


class EditRequest(BaseModel):
    version: int = Field(ge=1)
    design: Design


class VersionRequest(BaseModel):
    version: int = Field(ge=1)

