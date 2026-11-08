from typing import Literal
from pydantic import Field
from . import Contract


class RetryDecisionV1(Contract):
    action: Literal['retry', 'rotate', 'stop', 'wait']
    failure_phase: str | None
    not_before: float | None
    remaining: int = Field(ge=0)
    reason: str


class ToolOutcomeV1(Contract):
    call_id: str
    name: str
    argument_hash: str
    outcome: Literal['ok', 'recoverable_error', 'blocked', 'outcome_unknown', 'awaiting_user']
    data: dict = Field(default_factory=dict)
    error: dict | None = None
    side_effect_state: str = 'none'
