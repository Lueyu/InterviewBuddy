"""Regression tests for actionable CodeSliceSpec >150-line window errors (fp:tool:64ad98b065797bba)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.ai.harness.tools import get_study_chat_native_tools, validate_tool_arguments
from app.ai.harness.tools.generic.code_tools import CODE_READ_SLICES_SPEC, CodeSliceSpec
from app.ai.llm.prompts import tools_schema_sha256

REPO_ROOT = Path(__file__).resolve().parents[2]
FROZEN_MANIFEST_PATH = REPO_ROOT / "docs" / "benchmarks" / "prompt-registry-manifest-20261201.json"


def test_over_150_lines_reports_exact_span_and_split_hint() -> None:
    path = "server/app/ai/primitives/zone_fingerprint.py"
    parsed, err = validate_tool_arguments(
        CODE_READ_SLICES_SPEC,
        json.dumps({"slices": [{"path": path, "start_line": 172, "end_line": 324}]}),
    )
    assert parsed is None
    assert err is not None
    assert err["ok"] is False
    assert err["error_code"] == "invalid_tool_arguments"
    assert err["errors"][0]["field"] == "slices.0"
    msg = str(err["errors"][0]["message"])
    assert "153" in msg
    assert "172-324" in msg
    assert "cannot exceed 150 lines" in msg
    assert "start_line=172,end_line=321" in msg
    assert "start_line=322,end_line=324" in msg
    assert "..." not in msg

    with pytest.raises(ValidationError) as exc_info:
        CodeSliceSpec(path=path, start_line=172, end_line=324)
    direct_msg = str(exc_info.value)
    assert "153" in direct_msg
    assert "start_line=172,end_line=321" in direct_msg
    assert "start_line=322,end_line=324" in direct_msg


def test_large_window_caps_split_hint_to_two_slices_plus_ellipsis() -> None:
    parsed_500, err_500 = validate_tool_arguments(
        CODE_READ_SLICES_SPEC,
        json.dumps({"slices": [{"path": "server/app/worker.py", "start_line": 1, "end_line": 500}]}),
    )
    assert parsed_500 is None and err_500 is not None
    msg_500 = str(err_500["errors"][0]["message"])
    assert "500" in msg_500
    assert "1-500" in msg_500
    assert "start_line=1,end_line=150" in msg_500
    assert "start_line=151,end_line=300" in msg_500
    assert "..." in msg_500
    assert "start_line=301" not in msg_500

    with pytest.raises(ValidationError) as exc_300:
        CodeSliceSpec(path="server/app/worker.py", start_line=1, end_line=300)
    msg_300 = str(exc_300.value.errors()[0]["msg"])
    assert "300" in msg_300
    assert "start_line=1,end_line=150" in msg_300
    assert "start_line=151,end_line=300" in msg_300
    assert "..." not in msg_300

    with pytest.raises(ValidationError) as exc_301:
        CodeSliceSpec(path="server/app/worker.py", start_line=1, end_line=301)
    msg_301 = str(exc_301.value.errors()[0]["msg"])
    assert "301" in msg_301
    assert "start_line=1,end_line=150" in msg_301
    assert "start_line=151,end_line=300" in msg_301
    assert "..." in msg_301
    assert "start_line=301" not in msg_301


def test_boundary_150_lines_passes() -> None:
    for start_line, end_line in ((1, 150), (8, 157)):
        parsed, err = validate_tool_arguments(
            CODE_READ_SLICES_SPEC,
            json.dumps({"slices": [{"path": "src/app.py", "start_line": start_line, "end_line": end_line}]}),
        )
        assert err is None and parsed is not None
        spec = CodeSliceSpec(path="src/app.py", start_line=start_line, end_line=end_line)
        assert spec.end_line - spec.start_line + 1 == 150


def test_end_line_before_start_line_unchanged() -> None:
    parsed, err = validate_tool_arguments(
        CODE_READ_SLICES_SPEC,
        json.dumps({"slices": [{"path": "src/app.py", "start_line": 50, "end_line": 10}]}),
    )
    assert parsed is None and err is not None
    msg = str(err["errors"][0]["message"])
    assert "end_line must be >= start_line" in msg
    assert "cannot exceed 150 lines" not in msg


def test_code_read_slices_tool_schema_matches_frozen_manifest() -> None:
    frozen = json.loads(FROZEN_MANIFEST_PATH.read_text(encoding="utf-8"))
    agent_tools_bundle = next(b for b in frozen["bundles"] if b["bundle_id"] == "study_chat.agent_tools")
    assert tools_schema_sha256(get_study_chat_native_tools()) == agent_tools_bundle["tool_schema_sha256"]

    schema = CODE_READ_SLICES_SPEC.to_openai_schema()
    assert schema["function"]["description"] == "Read bounded 1-based line slices (<=150 lines each) from safe source files."
    assert (
        schema["function"]["parameters"]["properties"]["slices"]["description"]
        == "Bounded 1-based line ranges (<=150 lines each)."
    )
