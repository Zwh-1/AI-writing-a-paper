"""Bounded authoring contracts; review/execution states are server-owned."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

PROTOCOL = 'paper.plan.v1'
COMPILER = 'paper.plan.compiler.v1'
Identity = Annotated[str, Field(min_length=1, max_length=100, pattern=r'^[\w.:-]+$')]
Text = Annotated[str, Field(min_length=1, max_length=6000)]

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')

class AbstractPlan(Strict):
    problem: Text
    approach: Text
    work_scope: Text
    result_questions: list[Text] = Field(default_factory=list, max_length=20)
    conclusion_questions: list[Text] = Field(default_factory=list, max_length=20)
    keywords: list[str] = Field(default_factory=list, max_length=12)

class PlanNode(Strict):
    id: Identity
    section_id: Identity
    outline_node_id: Identity | None = None
    title: Annotated[str, Field(min_length=1, max_length=300)]
    kind: Annotated[str, Field(min_length=1, max_length=60)] = 'body'
    parent_id: Identity | None = None
    heading_node_id: Identity | None = None
    new_section: bool = False
    purpose: Text
    receives: list[str] = Field(default_factory=list, max_length=20)
    delivers: list[str] = Field(default_factory=list, max_length=20)
    scope_out: list[str] = Field(default_factory=list, max_length=20)
    task_ids: list[Identity] = Field(default_factory=list, max_length=60)

class WritingTask(Strict):
    id: Identity
    node_id: Identity
    question: Text
    required_points: list[Text] = Field(min_length=1, max_length=20)
    analysis: list[str] = Field(default_factory=list, max_length=20)
    assertion: Literal['description', 'inference', 'result', 'translation'] = 'description'
    evidence_requirement_ids: list[Identity] = Field(default_factory=list, max_length=30)
    visual_ids: list[Identity] = Field(default_factory=list)
    claim_ids: list[Identity] = Field(default_factory=list, max_length=20)
    acceptance: list[Text] = Field(min_length=1, max_length=20)
    words_min: int = Field(default=100, ge=0, le=20000)
    words_max: int = Field(default=350, ge=1, le=30000)
    atomic_group: Identity | None = None

class EvidenceRequirement(Strict):
    id: Identity
    question: Text
    source_types: list[Literal['code', 'literature', 'material', 'author', 'test_definition', 'execution', 'data', 'deployment']] = Field(min_length=1, max_length=8)
    evidence_ids: list[Identity] = Field(default_factory=list, max_length=40)
    required: bool = True
    expected_scope: dict[str, str] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list, max_length=20)

class VisualRequirement(Strict):
    id: Identity
    anchor_task_id: Identity
    title: Annotated[str, Field(min_length=1, max_length=300)]
    kind: Literal['diagram', 'screenshot', 'table', 'chart']
    purpose: Text
    content: list[Text] = Field(min_length=1, max_length=30)
    requirement_ids: list[Identity] = Field(default_factory=list, max_length=20)
    existing_plan_id: Identity | None = None
    artifact_id: Identity | None = None
    required: bool = True
    allows_text_alternative: bool = False
    completion_checks: list[Text] = Field(min_length=1, max_length=20)

class PreparationTask(Strict):
    id: Identity
    kind: Literal['locate', 'read', 'organize', 'experiment', 'screenshot', 'visual', 'decision']
    title: Text
    requirement_ids: list[Identity] = Field(default_factory=list, max_length=30)
    visual_ids: list[Identity] = Field(default_factory=list)
    method: Text
    output: Text
    completion_checks: list[Text] = Field(min_length=1, max_length=20)
    environment: dict[str, str] = Field(default_factory=dict)
    block_scope: Literal['task', 'core', 'optional'] = 'task'

class PlanEdge(Strict):
    producer: Identity
    consumer: Identity
    relation: Literal['uses_plan', 'needs_evidence', 'needs_result', 'follows_output', 'references']
    consumed_fields: list[str] = Field(default_factory=list, max_length=20)

class PlanDocument(Strict):
    protocol: Literal['paper.plan.v1'] = PROTOCOL
    research_question: Text
    work_scope: Text
    terminology: dict[str, str] = Field(default_factory=dict)
    abstract_plan: AbstractPlan
    nodes: list[PlanNode] = Field(min_length=1, max_length=100)
    tasks: list[WritingTask] = Field(min_length=1, max_length=1500)
    requirements: list[EvidenceRequirement] = Field(default_factory=list, max_length=2000)
    visuals: list[VisualRequirement] = Field(default_factory=list)
    preparations: list[PreparationTask] = Field(default_factory=list, max_length=1000)
    edges: list[PlanEdge] = Field(default_factory=list, max_length=4000)
    unresolved_core: list[Text] = Field(default_factory=list, max_length=30)

class IncompletePlanDocument(PlanDocument):
    tasks: list[WritingTask] = Field(default_factory=list,max_length=1500)

class BindingReview(Strict):
    requirement_id: Identity
    status: Literal['supports', 'partial', 'contradicts', 'insufficient']
    evidence_ids: list[Identity] = Field(default_factory=list, max_length=40)
    reason: Text
    limitations: list[str] = Field(default_factory=list, max_length=20)

class SemanticReview(Strict):
    coverage_complete: bool
    findings: list[dict] = Field(default_factory=list, max_length=300)
    bindings: list[BindingReview] = Field(default_factory=list, max_length=2000)
    summary: Text

class CoverageItem(Strict):
    task_id: Identity
    status: Literal['covered', 'partial', 'missing']
    node_ids: list[Identity] = Field(default_factory=list, max_length=100)
    reason: Text

class CoverageReview(Strict):
    coverage_complete: bool = False
    findings: list[dict] = Field(default_factory=list, max_length=300)
    items: list[CoverageItem] = Field(default_factory=list, max_length=1500)
    summary: Text
