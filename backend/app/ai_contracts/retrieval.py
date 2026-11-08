from pydantic import Field, model_validator
from . import Contract


class MatchedChunkV1(Contract):
    unit_id: str
    chunk_id: str
    start_cp: int = Field(ge=0)
    end_cp: int = Field(ge=0)
    text_hash: str
    parse_id: str
    file_hash: str
    channel: str
    score: float

    @model_validator(mode='after')
    def valid_range(self):
        if self.end_cp < self.start_cp:
            raise ValueError('Invalid code point range')
        return self


class RankingTraceV1(Contract):
    source_ref: dict
    channel: str
    channel_rank: int = Field(ge=1)
    upstream: dict = Field(default_factory=dict)
    matched_chunks: list[dict] = Field(default_factory=list)
    selected_by: str
    strategy_version: str = 'channel_order_v2'
