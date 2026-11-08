from typing import Literal
from pydantic import Field
from . import Contract


class ReadingReceiptV1(Contract):
    schema_version: Literal['reading.receipt.v1'] = 'reading.receipt.v1'
    receipt_id: str
    question_hash: str
    source_ref: dict
    requested_scope: dict
    provided_passages: list[dict]
    omitted: list[dict] = Field(default_factory=list)
    requested_scope_complete: bool
    document_text_complete: bool | None = None
    semantic_context_status: Literal['unassessed', 'needs_more_context', 'reviewed_for_question'] = 'unassessed'
    semantic_support: str = 'unverified'
    reading_origin: dict = Field(default_factory=dict)
