from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from agentflow.rag_schema import CitedClaim

FileKind = Literal['docx', 'xlsx']
Verdict = Literal['verified', 'partial', 'unverified']


class Plan(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    objective: str = Field(max_length=300)
    steps: list[str] = Field(min_length=1, max_length=6)
    research: Literal['none', 'github', 'web', 'knowledge']
    search_queries: list[str] = Field(default_factory=list, max_length=3)
    repositories: list[str] = Field(default_factory=list, max_length=8)
    urls: list[str] = Field(default_factory=list, max_length=3)
    browse: bool = False
    target_count: int = Field(default=0, ge=0, le=8)
    deliverables: list[FileKind] = Field(default_factory=list, max_length=2)


class Source(BaseModel):
    id: str
    kind: Literal['github', 'web', 'search', 'knowledge']
    title: str
    url: str
    summary: str
    queried_at: datetime
    api_url: str | None = None
    readme_url: str | None = None
    stars: int | None = None
    license: str | None = None
    knowledge_base_id: str | None = None
    document_id: str | None = None
    chunk_id: str | None = None
    locator: str | None = None
    heading: str | None = None
    page: int | None = None
    paragraph: int | None = None
    worksheet: str | None = None
    row: int | None = None
    score: float | None = None


class Finding(BaseModel):
    source_id: str
    status: Verdict
    core: str = Field(default='', max_length=400)
    scenario: str = Field(default='', max_length=400)
    note: str = Field(default='', max_length=400)


class Conclusion(BaseModel):
    text: str = Field(max_length=500)
    excerpt: str = Field(max_length=500)


class ActionItem(BaseModel):
    item: str = Field(max_length=350)
    owner: str = Field(default='', max_length=100)
    deadline: str = Field(default='', max_length=100)
    excerpt: str = Field(max_length=500)


class ResearchVerification(BaseModel):
    status: Verdict
    summary: str = Field(max_length=700)
    findings: list[Finding] = Field(default_factory=list, max_length=12)
    conclusions: list[Conclusion] = Field(default_factory=list, max_length=15)
    actions: list[ActionItem] = Field(default_factory=list, max_length=20)
    issues: list[str] = Field(default_factory=list, max_length=12)
    supplement_query: str = Field(default='', max_length=220)
    supplement_repositories: list[str] = Field(default_factory=list, max_length=5)


class Verification(ResearchVerification):
    claims: list[CitedClaim] = Field(default_factory=list, max_length=20)


class ReportDraft(BaseModel):
    title: str = Field(min_length=1, max_length=70)
    overview: str = Field(min_length=1, max_length=650)


class FileInfo(BaseModel):
    id: UUID
    format: FileKind
    name: str
    size: int
