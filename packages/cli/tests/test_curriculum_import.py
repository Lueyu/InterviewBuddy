"""Tests for `interviewbuddy curriculum import` CLI command."""
from __future__ import annotations

import json
from pathlib import Path

import httpx

from interviewbuddy_cli.main import main


def test_cli_curriculum_import_single_file_and_directory(tmp_path: Path):
    lesson_dir = tmp_path / "lessons"
    lesson_dir.mkdir()
    (lesson_dir / "01.json").write_text(
        json.dumps(
            {
                "external_key": "d4_hybrid_rag_v2",
                "title": "Hybrid RAG v2",
                "order_no": 4,
                "body_markdown": "## 1. Overview\nHello RAG",
                "cards": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/study/curriculum/import"
        assert request.headers.get("authorization") == "Bearer ib_dev_testtoken"
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={"imported": len(body["items"]), "updated": 0, "unchanged": 0, "items": [{"external_key": "d4_hybrid_rag_v2", "note_id": 1, "version_id": 1}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    ib_home = str(tmp_path / "ib_home")
    rc = main(
        [
            "--ib-home",
            ib_home,
            "curriculum",
            "import",
            str(lesson_dir),
            "--server",
            "http://127.0.0.1:8000",
            "--token",
            "ib_dev_testtoken",
        ],
        http_client=client,
    )
    assert rc == 0
    assert len(captured) == 1
    assert captured[0]["items"][0]["external_key"] == "d4_hybrid_rag_v2"
