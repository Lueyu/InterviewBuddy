"""Zero-ORM stateless AI primitives: token counting, untrusted source envelopes, and 4-zone prefix fingerprinting.

Leaf package inside `app.ai`: MUST NOT import ORM/SQLAlchemy or any sibling `app.ai.*` subpackage.
"""
from __future__ import annotations

from app.ai.primitives import token_counter, untrusted_envelope, zone_fingerprint
from app.ai.primitives.token_counter import (
    DEFAULT_TOKEN_COUNTER,
    IMAGE_PART_FIXED_TOKENS,
    TokenCounter,
    TokenEstimate,
)
from app.ai.primitives.untrusted_envelope import (
    MAX_SOURCE_FLAGS,
    SOURCE_AUTHORITY_CONTRACT,
    SourceFlag,
    SourceReview,
    source_json,
    source_review,
)
from app.ai.primitives.zone_fingerprint import (
    PREFIX_BREAK_ZONES,
    FourZoneTelemetry,
    compute_four_zone_telemetry,
    refine_prefix_break_zone,
)

__all__ = [
    "DEFAULT_TOKEN_COUNTER",
    "FourZoneTelemetry",
    "IMAGE_PART_FIXED_TOKENS",
    "MAX_SOURCE_FLAGS",
    "PREFIX_BREAK_ZONES",
    "SOURCE_AUTHORITY_CONTRACT",
    "SourceFlag",
    "SourceReview",
    "TokenCounter",
    "TokenEstimate",
    "compute_four_zone_telemetry",
    "refine_prefix_break_zone",
    "source_json",
    "source_review",
    "token_counter",
    "untrusted_envelope",
    "zone_fingerprint",
]
