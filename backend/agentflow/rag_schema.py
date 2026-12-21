from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')

    name: str = Field(min_length=1, max_length=80)


class KnowledgeBase(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    document_count: int = 0
    chunk_count: int = 0


class KnowledgeDocument(BaseModel):
    id: UUID
    knowledge_base_id: UUID
    filename: str
    size: int
    status: Literal['processing', 'ready', 'failed', 'deleting']
    chunk_count: int = 0
    error: str | None = None
    created_at: datetime


class EvidenceQuote(BaseModel):
    source_id: str
    quote: str = Field(min_length=4, max_length=450)


class CitedClaim(BaseModel):
    text: str = Field(min_length=1, max_length=550)
    label: str = Field(default='', max_length=100)
    value: int | float | str | None = None
    unit: str = Field(default='', max_length=40)
    citations: list[EvidenceQuote] = Field(min_length=1, max_length=4)
