"""Red->Green regression tests for render_visual:diagram unlabeled edges & actionable validator hints (fp=tool:cb5d1c6efa362411)."""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError, field_validator

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/interviewbuddy_core_test",
)

from app.entrypoints.runtime_assembly import register_runtime_hooks  # noqa: E402

register_runtime_hooks()

from app.ai.harness.loop.react_helpers import execute_visual_render_call  # noqa: E402
from app.ai.harness.tools.generic.visual_tool import (  # noqa: E402
    _SAFE_VALIDATOR_REASONS,
    _spec_issue,
)


def test_diagram_accepts_two_element_and_empty_label_edges_from_tr_fdc59d73() -> None:
    """Mirror real qwen4-max TR-FDC59D73 payload: 2-element [from, to], None, and empty-string edges must normalize cleanly."""
    spec = {
        "title": "Hybrid RAG 检索链路",
        "summary": "展示倒排索引与向量索引的并行召回和 RRF 融合",
        "kind": "flow",
        "basis": "teaching",
        "nodes": ["用户提问", "查询改写", "分发器", "BM25 倒排", "HNSW 向量", "RRF 融合"],
        "edges": [
            [0, 1],
            [1, 2, ""],
            [2, 3, None],
            [2, 4, "  "],
            [3, 5, "top-k"],
            [4, 5, "top-k"],
        ],
        "sources": [],
    }
    block, err = execute_visual_render_call(
        "render_visual",
        {"kind": "diagram", "spec": spec},
        sources=[],
        position=0,
    )
    assert err is None, f"Expected valid diagram block, got error: {err}"
    assert block is not None
    assert block["type"] == "diagram"
    assert block["edges"][0] == [0, 1, ""]
    assert block["edges"][1] == [1, 2, ""]
    assert block["edges"][2] == [2, 3, ""]
    assert block["edges"][3] == [2, 4, ""]
    assert block["edges"][4] == [3, 5, "top-k"]


@pytest.mark.parametrize(
    ("bad_edge", "expected_reason"),
    [
        ([0, 99, "SECRET_TOKEN_SHOULD_NOT_ECHO"], "edge index out of range"),
        ([-1, 1, "neg"], "edge index out of range"),
        ([True, 1, "bool"], "must be an integer (not bool)"),
        ([0, False], "must be an integer (not bool)"),
        ([0.0, 1, "float"], "must be an integer (not bool)"),
        (["0", 1, "str"], "must be an integer (not bool)"),
        ([0, 1, 123], "edge label invalid"),
        ([0, 1, "x" * 101], "edge label invalid"),
        ([0, 1, "ok", "extra"], "edge must be"),
        ([0], "edge must be"),
    ],
)
def test_diagram_still_rejects_malformed_edges_and_surfaces_safe_validator_reason(
    bad_edge: list[object],
    expected_reason: str,
) -> None:
    """Malformed edges must still fail strictly AND expose actionable static reason (never opaque value_error)."""
    spec = {
        "title": "非法边边界测试",
        "summary": "验证越界、布尔、浮点、超长或非法元组边仍被严格拒绝",
        "kind": "flow",
        "basis": "teaching",
        "nodes": ["A", "B"],
        "edges": [bad_edge],
        "sources": [],
    }
    block, err = execute_visual_render_call(
        "render_visual",
        {"kind": "diagram", "spec": spec},
        sources=[],
        position=0,
    )
    assert block is None
    assert isinstance(err, dict)
    assert err["error_code"] == "INVALID_VISUAL_SPEC"
    msg = str(err.get("message") or "")
    assert expected_reason in msg, f"Expected {expected_reason!r} in message, got: {msg!r}"
    assert "SECRET_TOKEN_SHOULD_NOT_ECHO" not in msg


def test_spec_issue_never_echoes_unlisted_validator_message_or_secrets() -> None:
    """Unlisted ValueError strings carrying raw user/model text must fall back to opaque value_error."""

    class _DynamicSecretModel(BaseModel):
        x: str

        @field_validator("x")
        @classmethod
        def _reject(cls, value: str) -> str:
            raise ValueError(f"bad secret value: {value}")

    with pytest.raises(ValidationError) as exc_info:
        _DynamicSecretModel(x="sk-live-SUPERSECRET123")

    issue = _spec_issue(exc_info.value, _DynamicSecretModel.model_json_schema())
    assert "sk-live-SUPERSECRET123" not in issue
    assert "bad secret value" not in issue
    assert "spec.x value_error" in issue


def test_safe_validator_reasons_stays_in_sync_with_teaching_schemas() -> None:
    """Prevent drift between static ValueError messages in schemas_a/b and _SAFE_VALIDATOR_REASONS."""
    schemas_dir = Path(__file__).resolve().parents[1] / "app" / "domains" / "study" / "teaching_tools"
    static_reasons: set[str] = set()
    for fname in ("schemas_a.py", "schemas_b.py"):
        tree = ast.parse((schemas_dir / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "ValueError"
                and len(node.exc.args) == 1
                and isinstance(node.exc.args[0], ast.Constant)
                and isinstance(node.exc.args[0].value, str)
            ):
                static_reasons.add(node.exc.args[0].value)
    assert static_reasons == set(_SAFE_VALIDATOR_REASONS), (
        f"Drift detected: missing={static_reasons - set(_SAFE_VALIDATOR_REASONS)}, "
        f"extra={set(_SAFE_VALIDATOR_REASONS) - static_reasons}"
    )
