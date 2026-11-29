"""Write contracts for editable originals, research facts and review records."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Role = Literal['rules','example','research','draft','data','supervisor']
Egress = Literal['local_only','selected_content','allowed']


class WriteContract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class FilePatch(WriteContract):
    role: Role = 'research'
    egress: Egress = 'selected_content'
    active: bool | Annotated[int, Field(ge=0,le=1)] = True


class PagePatch(WriteContract):
    expected_text_hash: str | None = Field(default=None,max_length=64)
    review_state: Literal['unreviewed','reviewed','not_applicable'] = 'unreviewed'
    review_note: Annotated[str, Field(max_length=20000)] = ''
    transcript: Annotated[str, Field(max_length=200000)] = ''


class FactPatch(WriteContract):
    label: Annotated[str, Field(min_length=1,max_length=300)] = '研究事实'
    statement: Annotated[str, Field(max_length=100000)] = ''
    status: Literal['planned','implemented','measured','confirmed','tested','observed'] = 'planned'
    verification: Literal['unverified','user_confirmed','artifact_linked','independently_checked',
        'verified','human_confirmed','human_reviewed','confirmed','reviewed','measured'] = 'unverified'
    source_ids: Annotated[list[Identifier], Field(max_length=2000)] = Field(default_factory=list)
    artifact_id: Identifier | None = None

    @field_validator('label')
    @classmethod
    def nonblank_label(cls,value):
        if not value.strip():raise ValueError('事实名称不能为空')
        return value.strip()

    @field_validator('source_ids')
    @classmethod
    def unique_sources(cls,value):
        return list(dict.fromkeys(value))

    @field_validator('artifact_id',mode='before')
    @classmethod
    def empty_artifact(cls,value):
        return None if value=='' else value


class MentorCreate(WriteContract):
    section_id: Identifier | None = None
    comment: Annotated[str, Field(min_length=1,max_length=20000)]

    @field_validator('section_id',mode='before')
    @classmethod
    def empty_section(cls,value):return None if value=='' else value


class MentorPatch(WriteContract):
    status: Literal['open','planned','candidate_ready','applied','rechecked','dismissed'] = 'open'
    resolution: Annotated[str, Field(max_length=20000)] = ''


class FindingPatch(WriteContract):
    status: Literal['open','reviewed','resolved','accepted_risk','addressed','dismissed','ignored']


class AnalysisRequest(WriteContract):
    file_id: Identifier
    sheet_name: str | int = 0
    csv_options: dict | None = None


class RevisionRecord(BaseModel):
    id: str
    section_id: str
    parent_id: str | None = None
    document: str
    text: str
    kind: str
    task_id: str | None = None
    created_at: str


class TaskSummary(BaseModel):
    id: str
    project_id: str | None = None
    kind: str
    status: Literal['queued','running','succeeded','failed','cancelled','incomplete','budget_blocked','outcome_unknown']
    phase: str = ''
    progress: int = 0
    error: str | None = None
    cancel_requested: int = 0
    attempt: int = 0
    created_at: str
    updated_at: str
    acknowledged_at: str | None = None
    acknowledged_note: str | None = None


class ExportArtifact(BaseModel):
    name: str
    role: Literal['archive','report','source','document']
    media_type: str
    download_url: str
    sha256: str
