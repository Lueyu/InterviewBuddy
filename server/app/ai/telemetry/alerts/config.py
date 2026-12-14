"""Trusted operator declarations. No HTTP input or provider credentials."""
import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ai.llm.billing import money


class AlertConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)

    scope: str = Field(default='default', pattern=r'^[a-zA-Z0-9_-]{1,48}$')
    deployment: str = Field(default='default', pattern=r'^[a-zA-Z0-9_-]{1,48}$')
    expected_role: Literal['project_worker'] = 'project_worker'
    interval_seconds: float = Field(default=60, ge=0.05, le=86400)
    collection_timeout_seconds: float = Field(default=10, ge=0.1, le=60)
    heartbeat_max_seconds: int = Field(default=120, ge=1, le=86400)
    queue_count: int = Field(default=20, ge=1, le=1000000)
    queue_oldest_seconds: int = Field(default=300, ge=1, le=604800)
    daily_cap_cny: str = '100'
    daily_token_cap: int = Field(default=10_000_000, ge=1, le=10_000_000_000)
    daily_ratio_percent: int = Field(default=200, ge=1, le=100000)
    error_window_seconds: int = Field(default=900, ge=1, le=86400)
    error_min_sample: int = Field(default=20, ge=1, le=1000000)
    error_percent: int = Field(default=20, ge=1, le=100)
    backup_max_seconds: int = Field(default=93600, ge=1, le=2592000)
    backup_receipt: str | None = None
    backup_database: str | None = None
    backup_owner_id: str | None = None
    retry_seconds: float = Field(default=60, ge=0.05, le=86400)
    max_attempts: int = Field(default=3, ge=1, le=3)
    smtp_loopback_test: bool = False
    smtp_timeout_seconds: float = Field(default=20, ge=0.1, le=30)

    @model_validator(mode='after')
    def validate_declarations(self):
        if money(self.daily_cap_cny) <= 0:
            raise ValueError('positive daily cap required')
        if self.backup_receipt is not None:
            path = Path(self.backup_receipt)
            if (not path.is_absolute() or not self.backup_database
                    or not re.fullmatch(r'[a-f0-9]{32}', self.backup_owner_id or '')):
                raise ValueError('absolute F6 receipt and expected identity required')
        return self

    @property
    def fingerprint(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def load_config(path: Path) -> AlertConfig:
    if not path.is_absolute() or path.stat().st_size > 65536:
        raise ValueError('bounded absolute operator config required')
    return AlertConfig.model_validate(json.loads(path.read_text(encoding='utf-8-sig')))
