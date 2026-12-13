"""Locale preferences belong to a request or an admitted turn, never to shared process state."""
import asyncio
import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.platform.i18n.core import message, negotiated_language, request_language, using_language
from app.domains.study.chat import teaching_action
from app.domains.study.notes import Citation, NoteOutput, NotePoint, render_note


@pytest.mark.parametrize(("header", "expected"), [
    ("", "zh-CN"), ("de", "zh-CN"), ("en-GB", "en"), ("en;q=0,zh-Hans", "zh-CN"),
    ("zh;q=.5, en-US;q=.9", "en"), ("en;q=oops, zh-TW", "zh-CN"),
])
def test_language_negotiation(header, expected):
    assert negotiated_language(header) == expected


def test_backend_catalogs_have_the_same_keys():
    root = Path(__file__).resolve().parents[1] / "app" / "locales"
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    assert read("en.json").keys() == read("zh-CN.json").keys()


def test_saved_note_language_applies_to_headings_and_keeps_citations():
    quote = "这是我原来提交的回答。"
    snapshot = [{"output_language": "en", "session_id": 3, "id": 8, "role": "user", "text": quote, "materials": []}]
    note = NoteOutput(title="Revision", points=[
        NotePoint(kind="explanation", text="The learner described their implementation.",
                  citations=[Citation(message_id=8, quote=quote)])
    ])
    body, sources = render_note(note, snapshot)
    assert "## Core explanation" in body and "[Message 8]" in body
    assert sources[0]["quote"] == quote


@pytest.mark.parametrize(("text", "action"), [
    ("Please interview me", "interview"), ("Review my answer", "critique"), ("Show a sequence diagram", "diagram"),
])
def test_english_learning_requests_select_the_matching_action(text, action):
    assert teaching_action("explain", text) == action
