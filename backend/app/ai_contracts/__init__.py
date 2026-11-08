"""Versioned contracts shared by the existing domain services."""
import hashlib
import json
from pydantic import BaseModel, ConfigDict


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
