from typing import Literal
from pydantic import Field, model_validator, TypeAdapter
from . import Contract, digest


class ReadingRange(Contract):
    source_ref: dict
    unit_id: str
    start_cp: int | None = Field(default=None, ge=0)
    end_cp: int | None = Field(default=None, ge=1)
    reason: str

    @model_validator(mode='after')
    def range_valid(self):
        if (self.start_cp is None)!=(self.end_cp is None) or self.start_cp is not None and self.end_cp<=self.start_cp:raise ValueError('Invalid reading range')
        return self


class ReadingPlanV1(Contract):
    schema_version: Literal['reading.plan.v1'] = 'reading.plan.v1'
    ranges: list[ReadingRange]
    gaps: list[str]


class ClaimReviewItem(Contract):
    claim_id: str
    support: Literal['supported', 'partial', 'unsupported', 'contradicted', 'unknown']
    passage_ids: list[str]
    conditions: list[str]
    reason: str


class ClaimReviewV1(Contract):
    schema_version: Literal['claim.review.v1'] = 'claim.review.v1'
    claims: list[ClaimReviewItem]


class SourceQuoteV1(Contract):
    source_id: str
    quote: str = Field(min_length=1)


class SemanticClaimV1(Contract):
    claim_id: str
    support: Literal['supported','partial','unsupported','contradicted','unknown']
    source_quotes: list[SourceQuoteV1] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    reason: str = ''


class PointReviewV1(Contract):
    point_id: str
    status: Literal['complete','partial','missing','unknown']
    paragraph_indices: list[int] = Field(default_factory=list)
    reason: str = ''
    evidence_text: str = ''


class ReviewFindingV1(Contract):
    kind: str = 'review_finding'
    message: str
    paragraph_index: int | None = Field(default=None,ge=0)
    severity: Literal['blocker','error','warning','info'] = 'warning'
    repair_query: str = ''


class SemanticResponseV1(Contract):
    coverage_complete: bool | None = None
    claim_reviews: list[SemanticClaimV1]
    point_reviews: list[PointReviewV1] = Field(default_factory=list)
    findings: list[ReviewFindingV1] = Field(default_factory=list)
    summary: str = ''


class EditOperation(Contract):
    node_id: str
    before: str
    after: str


class AssistantReplyV1(Contract):
    schema_version: Literal['assistant.reply.v1'] = 'assistant.reply.v1'
    text: str = Field(min_length=1)
    citations: list[str]
    gaps: list[str] = Field(default_factory=list)
    operations: list[EditOperation] = Field(default_factory=list)


class ToolActionV1(Contract):
    action: Literal['tool']
    name: str
    arguments: dict


class FinalActionV1(Contract):
    action: Literal['final']
    reply: AssistantReplyV1


AssistantActionV1=__import__('typing').Annotated[ToolActionV1 | FinalActionV1,Field(discriminator='action')]


def action(value):return TypeAdapter(AssistantActionV1).validate_python(value).model_dump(mode='json')


REGISTRY = {'reading.plan.v1': ReadingPlanV1, 'claim.review.v1': ClaimReviewV1,
            'assistant.reply.v1': AssistantReplyV1, 'tool.action.v1': ToolActionV1,
            'final.action.v1': FinalActionV1}


def schema(identity):
    value = REGISTRY[identity].model_json_schema()
    return {'version': identity, 'schema': value, 'hash': digest(value)}


def validate(identity, value):
    return REGISTRY[identity].model_validate(value).model_dump(mode='json')
