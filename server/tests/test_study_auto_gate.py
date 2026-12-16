"""Contract for the offline candidate gate, independent of any model or database."""
from __future__ import annotations

from pathlib import Path

import pytest

from acceptance import auto_quality as quality


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"])
def test_frozen_router_captures_exact_source_and_rejects_reused_versions(line_end):
    path = Path(__file__).parents[1] / "app" / quality.ROUTER_PATH
    lf = path.read_bytes().replace(b"\r\n", b"\n")
    source = lf.replace(b"\n", line_end)
    digest = quality.digest(source)
    quality.check_frozen_router(digest, lf)
    previous = lf.replace(quality.GATE_VERSION.encode(), b"study-auto-v2.2")
    quality.check_frozen_router(digest, previous)
    with pytest.raises(ValueError, match="version"):
        quality.check_frozen_router(digest, lf + b"# changed with same version\n")
    with pytest.raises(ValueError, match="digest"):
        quality.check_frozen_router(quality.digest(source + b"\n"), previous)


@pytest.mark.parametrize(("suite", "count", "correct", "f1"), [
    ("primary", 44, 25, 0.5625327053898482),
    ("confirmation", 24, 18, 0.7333333333333334),
])
def test_offline_quality_gate_rejects_empty_partial_or_regressed_suites(suite, count, correct, f1):
    metrics = dict(count=count, correct=correct, macro_f1=f1, abstain_or_invalid=0, errors=0)
    quality.check_routing_floor(suite, metrics)
    for bad in [dict(count=0), dict(count=count-1), dict(correct=correct-1),
                dict(macro_f1=None), dict(macro_f1=f1-0.001), dict(errors=1), dict(abstain_or_invalid=1)]:
        with pytest.raises(ValueError, match="quality"):
            quality.check_routing_floor(suite, {**metrics, **bad})
