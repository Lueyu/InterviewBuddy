"""H5 backend tests: strict CSP and defense-in-depth security headers middleware."""
from __future__ import annotations

import base64
import hashlib
import re
import runpy
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, WebSocket
from starlette.responses import JSONResponse, StreamingResponse
from starlette.testclient import TestClient

from app import config
from app.api import recovery_guard
from app.api.security_headers import (
    DEFAULT_THEME_BOOT_SCRIPT_HASHES,
    SecurityHeadersMiddleware,
    compute_script_sha256,
    extract_inline_script_hashes,
)
from app.main import app
from app.platform.runtime.recovery_control import RecoveryBlocked

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_INDEX_HTML = REPO_ROOT / "web" / "index.html"


def _parse_csp(header_value: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for raw_part in header_value.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        tokens = part.split()
        directives[tokens[0].lower()] = tokens[1:]
    return directives


def _assert_security_headers(headers: httpx.Headers) -> dict[str, list[str]]:
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    perm = headers["Permissions-Policy"]
    for blocked in ("camera=()", "geolocation=()", "payment=()", "usb=()"):
        assert blocked in perm
    assert "microphone=()" not in perm

    csp = _parse_csp(headers["Content-Security-Policy"])
    assert csp["default-src"] == ["'self'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["object-src"] == ["'none'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert csp["form-action"] == ["'self'"]
    assert "'self'" in csp["script-src"]
    assert "'wasm-unsafe-eval'" in csp["script-src"]
    assert "'unsafe-inline'" not in csp["script-src"]
    assert "'unsafe-eval'" not in csp["script-src"]
    assert "'self'" in csp["style-src"] and "'unsafe-inline'" in csp["style-src"]
    assert set(csp["img-src"]) >= {"'self'", "data:", "blob:"}
    assert set(csp["font-src"]) >= {"'self'", "data:"}
    assert set(csp["media-src"]) >= {"'self'", "blob:", "data:"}
    assert set(csp["worker-src"]) >= {"'self'", "blob:"}
    assert set(csp["frame-src"]) >= {"'self'", "blob:"}
    assert set(csp["connect-src"]) >= {
        "'self'",
        "ws:",
        "wss:",
        "http://127.0.0.1:*",
        "http://localhost:*",
        "https:",
    }
    return csp


def test_default_csp_hash_matches_actual_web_index_html_inline_script():
    raw_html = WEB_INDEX_HTML.read_bytes().decode("utf-8")
    matches = re.findall(r"<script(?![^>]*\bsrc\b)[^>]*>(.*?)</script>", raw_html, re.S | re.I)
    assert len(matches) == 1, f"Expected exactly 1 inline boot <script> in web/index.html, got {len(matches)}"
    inline_body = matches[0]
    lf_body = inline_body.replace("\r\n", "\n").replace("\r", "\n")
    expected_lf = "'sha256-" + base64.b64encode(hashlib.sha256(lf_body.encode("utf-8")).digest()).decode("ascii") + "'"
    expected_raw = "'sha256-" + base64.b64encode(hashlib.sha256(inline_body.encode("utf-8")).digest()).decode("ascii") + "'"

    assert expected_lf in DEFAULT_THEME_BOOT_SCRIPT_HASHES
    assert expected_raw in DEFAULT_THEME_BOOT_SCRIPT_HASHES
    extracted = extract_inline_script_hashes(raw_html)
    assert expected_lf in extracted
    assert expected_raw in extracted


@pytest.mark.asyncio
async def test_security_headers_on_healthz_api_and_error_responses(monkeypatch):
    monkeypatch.setattr(recovery_guard, "require_normal", AsyncMock(return_value=None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        # 1. Health endpoint
        health = await client.get("/healthz")
        assert health.status_code == 200
        csp = _assert_security_headers(health.headers)
        for token in DEFAULT_THEME_BOOT_SCRIPT_HASHES:
            assert token in csp["script-src"]

        # 2. API 404 error response
        missing = await client.get("/api/v1/__h5_nonexistent_route")
        assert missing.status_code == 404
        _assert_security_headers(missing.headers)

        # 3. CORS preflight preserves Access-Control headers alongside security headers
        preflight = await client.options(
            "/healthz",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("Access-Control-Allow-Origin") == "http://localhost:5173"
        _assert_security_headers(preflight.headers)

    # 4. 503 RecoveryBlocked error response also gets full security headers
    monkeypatch.setattr(recovery_guard, "require_normal", AsyncMock(side_effect=RecoveryBlocked()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        blocked = await client.get("/api/v1/settings/workspaces")
        assert blocked.status_code == 503
        _assert_security_headers(blocked.headers)


@pytest.mark.asyncio
async def test_security_headers_present_on_unhandled_500_error_boundary(monkeypatch):
    monkeypatch.setattr(recovery_guard, "require_normal", AsyncMock(return_value=None))
    err_app = runpy.run_path(str(Path(config.__file__).with_name("main.py")))["app"]

    @err_app.get("/__h5_boom")
    async def boom():
        raise RuntimeError("synthetic-h5-fault")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=err_app), base_url="http://fixture") as client:
        resp = await client.get("/__h5_boom")
        assert resp.status_code == 500
        _assert_security_headers(resp.headers)


@pytest.mark.asyncio
async def test_security_headers_on_spa_html_and_dynamic_index_script_hash(tmp_path, monkeypatch):
    build = tmp_path / "dist"
    (build / "assets").mkdir(parents=True)
    custom_script = "window.__IB_BOOT__ = 'v1';"
    (build / "index.html").write_text(
        f"<!doctype html><html><head><script>{custom_script}</script></head><body>ok</body></html>",
        encoding="utf-8",
    )
    (build / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    dotenv = tmp_path / ".env"
    dotenv.write_text("STATIC_DIR=dist\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STATIC_DIR", raising=False)
    settings = config.Settings(_env_file=dotenv)
    monkeypatch.setattr(config, "get_settings", lambda: settings)

    spa_app = runpy.run_path(str(Path(config.__file__).with_name("main.py")))["app"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=spa_app), base_url="http://fixture") as client:
        for path in ("/", "/welcome", "/chat/42"):
            resp = await client.get(path)
            assert resp.status_code == 200
            csp = _assert_security_headers(resp.headers)
            assert compute_script_sha256(custom_script) in csp["script-src"]

        # Hot-replace index.html with a different inline boot script (larger size triggers cache refresh)
        updated_script = "window.__IB_BOOT__ = 'v2-updated-build';"
        (build / "index.html").write_text(
            f"<!doctype html><html><head><script>{updated_script}</script></head><body>ok2</body></html>",
            encoding="utf-8",
        )
        resp2 = await client.get("/welcome")
        assert resp2.status_code == 200
        csp2 = _assert_security_headers(resp2.headers)
        assert compute_script_sha256(updated_script) in csp2["script-src"]


@pytest.mark.asyncio
async def test_openapi_docs_enabled_does_not_break(monkeypatch):
    monkeypatch.setenv("INTERVIEWBUDDY_ENABLE_OPENAPI", "1")
    monkeypatch.setattr(recovery_guard, "require_normal", AsyncMock(return_value=None))
    docs_app = runpy.run_path(str(Path(config.__file__).with_name("main.py")))["app"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=docs_app), base_url="http://fixture") as client:
        docs_resp = await client.get("/api/docs")
        assert docs_resp.status_code == 200
        _assert_security_headers(docs_resp.headers)
        schema_resp = await client.get("/api/openapi.json")
        assert schema_resp.status_code == 200
        _assert_security_headers(schema_resp.headers)


@pytest.mark.asyncio
async def test_sse_streaming_and_custom_header_preservation():
    mini = FastAPI()
    mini.add_middleware(SecurityHeadersMiddleware)

    @mini.get("/sse")
    async def sse():
        async def gen():
            yield b"event: token\ndata: hello\n\n"
            yield b"event: done\ndata: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @mini.get("/custom")
    async def custom():
        return JSONResponse({"ok": True}, headers={"X-Frame-Options": "SAMEORIGIN"})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mini), base_url="http://fixture") as client:
        chunks: list[str] = []
        async with client.stream("GET", "/sse") as stream_resp:
            assert stream_resp.status_code == 200
            assert stream_resp.headers["content-type"].startswith("text/event-stream")
            _assert_security_headers(stream_resp.headers)
            async for line in stream_resp.aiter_lines():
                if line:
                    chunks.append(line)
        assert chunks == ["event: token", "data: hello", "event: done", "data: [DONE]"]

        # setdefault preserves explicit route header while filling remaining security headers
        custom_resp = await client.get("/custom")
        assert custom_resp.status_code == 200
        assert custom_resp.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert custom_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert "Content-Security-Policy" in custom_resp.headers


def test_websocket_upgrade_passes_through_untouched():
    ws_app = FastAPI()
    ws_app.add_middleware(SecurityHeadersMiddleware)

    @ws_app.websocket("/ws/ping")
    async def ws_ping(websocket: WebSocket):
        await websocket.accept()
        msg = await websocket.receive_text()
        await websocket.send_text(f"pong:{msg}")
        await websocket.close()

    with TestClient(ws_app) as client:
        with client.websocket_connect("/ws/ping") as ws:
            ws.send_text("edge-hb")
            assert ws.receive_text() == "pong:edge-hb"
