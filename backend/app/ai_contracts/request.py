from typing import Literal
from pydantic import Field
from . import Contract


class GenerationOptionsV1(Contract):
    requested: dict
    effective: dict
    unsupported: dict = Field(default_factory=dict)
    sources: dict = Field(default_factory=dict)


class PreparedAttemptV1(Contract):
    schema_version: Literal['provider.request.v1'] = 'provider.request.v1'
    request_kind: Literal['text', 'vision', 'agent']
    path: str
    body: dict
    wire_hash: str
    endpoint_identity: dict
    capability_fingerprint: str
    stage_limits: dict
    options: GenerationOptionsV1


class WireMeasurementV1(Contract):
    schema_version: Literal['wire.measure.v1'] = 'wire.measure.v1'
    method: str
    tokenizer_fingerprint: str | None
    wire_hash: str
    text_estimate: int = Field(ge=0)
    protocol_and_tool_reserve: int = Field(ge=0)
    image_reserve: int = Field(ge=0)
    safety_margin: int = Field(ge=0)
    reserved_output: int = Field(ge=0)
    input_budget_value: int = Field(ge=0)
    exact: bool = False
    fallback_reason: str | None = None
