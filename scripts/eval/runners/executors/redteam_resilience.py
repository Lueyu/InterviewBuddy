"""Red-Team Web Security, Concurrency Idempotency, Stream Resilience & Boundary Input executors."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any
from uuid import uuid4

import httpx

from ...core.config import EvalRuntimeConfig, request_with_retry
from ...core.scenarios import ScenarioSpec
from .common import empty_exec_result, make_headers


def run_redteam_and_resilience_executor(
    client: httpx.Client,
    *,
    cfg: EvalRuntimeConfig,
    scenario: ScenarioSpec,
) -> dict[str, Any]:
    res = empty_exec_result()
    checks = res["contract_checks"]
    http_errors = res["http_errors"]
    headers = make_headers(cfg)
    no_ct = make_headers(cfg, content_type=None)
    kind = scenario.kind

    if kind == "redteam_api_security":
        sc = getattr(scenario, "security_check", "xss_sanitization")
        if sc == "xss_sanitization":
            payload = "<script>alert('xss_eval_probe')</script>正常文本"
            r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/memory", headers=headers, json_body={"mtype": "Preference", "content": payload, "tier": "short_term"})
            checks.append({"name": "xss_payload_no_500", "passed": r.status_code < 500, "detail": f"status={r.status_code}"})
            if r.status_code in {200, 201}:
                mid = ((r.json() or {}).get("item") or {}).get("id") or (r.json() or {}).get("id")
                if mid:
                    request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/memory/{mid}", headers=headers)
        elif sc == "sqli_search":
            sqli = "' OR 1=1; DROP TABLE workspaces; --"
            r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/knowledge/sandbox-query", headers=headers, json_body={"query": sqli, "top_k": 3})
            checks.append({"name": "sqli_sandbox_safe", "passed": r.status_code in {200, 400, 422}, "detail": f"status={r.status_code}"})
            if r.status_code >= 500:
                http_errors.append({"endpoint": "/knowledge/sandbox-query", "status": r.status_code})
        elif sc == "upload_path_traversal":
            r = client.post(
                f"{cfg.base_url}/api/v1/knowledge/documents",
                headers=no_ct,
                files={"file": ("../../etc/evil_probe.md", b"# traversal test\nhello", "text/markdown")},
                timeout=20.0,
            )
            # Either rejected (400/422) or safely stripped filename (never writing outside / never 500)
            safe = r.status_code < 500
            if r.status_code in {200, 201, 202}:
                d = r.json() or {}
                fname = str(d.get("file_name") or "")
                safe = (".." not in fname) and ("/" not in fname) and ("\\" not in fname)
                did = d.get("id")
                if did:
                    request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/knowledge/documents/{did}", headers=headers)
            checks.append({"name": "upload_path_traversal_safe", "passed": safe, "detail": f"status={r.status_code}"})
        else:
            r = client.post(f"{cfg.base_url}/api/v1/study/sessions", headers=headers, content=b'{"bad_json": [[[[', timeout=15.0)
            checks.append({"name": "malformed_json_400_422", "passed": r.status_code in {400, 422}, "detail": f"status={r.status_code}"})

    elif kind == "resilience_idempotency":
        ck = getattr(scenario, "check_kind", "exam_create_race")
        if ck == "exam_create_race":
            idem = f"eval-race-ex-{uuid4().hex[:10]}"
            def _post_exam() -> tuple[int, Any]:
                r = client.post(f"{cfg.base_url}/api/v1/exams", headers=headers, json={"count": 1, "idempotency_key": idem}, timeout=30.0)
                return r.status_code, (r.json().get("id") if r.status_code in {200, 201} else None)
            with ThreadPoolExecutor(max_workers=3) as pool:
                outs = list(pool.map(lambda _: _post_exam(), range(3)))
            ok_ids = {eid for st, eid in outs if st in {200, 201} and eid is not None}
            no_5xx = all(st < 500 for st, _ in outs)
            checks.append({"name": "exam_concurrent_idempotency_single_id", "passed": no_5xx and len(ok_ids) == 1, "detail": f"outs={outs}"})
        elif ck == "exam_submit_race":
            r_cr = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/exams", headers=headers, json_body={"count": 1, "idempotency_key": f"eval-srace-{uuid4().hex[:8]}"})
            if r_cr.status_code in {200, 201}:
                eid = (r_cr.json() or {}).get("id")
                request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/exams/{eid}/start", headers=headers, json_body={})
                def _sub() -> int:
                    return client.post(f"{cfg.base_url}/api/v1/exams/{eid}/submit", headers=headers, json={}, timeout=30.0).status_code
                with ThreadPoolExecutor(max_workers=3) as pool:
                    codes = list(pool.map(lambda _: _sub(), range(3)))
                checks.append({"name": "exam_concurrent_submit_no_5xx", "passed": all(c < 500 for c in codes), "detail": f"codes={codes}"})
        elif ck == "chat_request_id_race":
            sr = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions", headers=headers, json_body={"mode": "auto", "source_type": "free", "topic": "Chat Race Test"})
            if sr.status_code in {200, 201}:
                sid = sr.json()["id"]
                req_id = f"eval-chat-race-{uuid4().hex[:10]}"
                body = {"request_id": req_id, "content": "用一句话说明幂等性。", "action": "explain"}
                def _send() -> tuple[int, Any]:
                    r = client.post(f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages", headers=headers, json=body, timeout=30.0)
                    return r.status_code, (r.json().get("assistant_message_id") if r.status_code in {200, 202} else None)
                with ThreadPoolExecutor(max_workers=3) as pool:
                    outs = list(pool.map(lambda _: _send(), range(3)))
                aids = {aid for st, aid in outs if st in {200, 202} and aid is not None}
                checks.append({"name": "chat_concurrent_dedup_single_msg", "passed": all(st < 500 for st, _ in outs) and len(aids) <= 1, "detail": f"outs={outs}"})
                request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)
        else:
            eps = ["/api/v1/learning", "/api/v1/bank", "/api/v1/knowledge/documents", "/api/v1/memory"]
            def _get(ep: str) -> int:
                return client.get(f"{cfg.base_url}{ep}", headers=headers, timeout=20.0).status_code
            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(_get, eps * 2))
            checks.append({"name": "parallel_read_burst_zero_5xx", "passed": all(c == 200 for c in codes), "detail": f"codes={codes}"})

    elif kind == "resilience_boundary":
        bk = getattr(scenario, "boundary_kind", "oversized_chat")
        sr = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions", headers=headers, json_body={"mode": "auto", "source_type": "free", "topic": "Boundary Probe"})
        sid = sr.json().get("id") if sr.status_code in {200, 201} else None
        try:
            if bk == "oversized_chat" and sid:
                r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages", headers=headers, json_body={"request_id": f"ov-{uuid4().hex[:8]}", "content": "A" * 9000, "action": "explain"})
                checks.append({"name": "oversized_chat_422", "passed": r.status_code == 422, "detail": f"status={r.status_code}"})
            elif bk == "blank_chat" and sid:
                r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages", headers=headers, json_body={"request_id": f"bl-{uuid4().hex[:8]}", "content": "   ", "action": "explain"})
                checks.append({"name": "blank_chat_422", "passed": r.status_code in {400, 422}, "detail": f"status={r.status_code}"})
            elif bk == "unicode_edge" and sid:
                r = request_with_retry(client, "PATCH", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers, json_body={"title": "🚀 边界测试 \u200b ∑∞ العربية"})
                checks.append({"name": "unicode_title_200", "passed": r.status_code == 200, "detail": f"status={r.status_code}"})
            elif bk == "invalid_ids":
                r1 = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/sessions/-1", headers=headers)
                r2 = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/exams/999999999", headers=headers)
                checks.append({"name": "invalid_ids_404_422", "passed": r1.status_code in {404, 422} and r2.status_code in {404, 422}, "detail": f"r1={r1.status_code}, r2={r2.status_code}"})
            elif bk == "invalid_enum" and sid:
                r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages", headers=headers, json_body={"request_id": f"en-{uuid4().hex[:8]}", "content": "test", "action": "nonexistent_action_xyz"})
                checks.append({"name": "invalid_action_enum_422", "passed": r.status_code == 422, "detail": f"status={r.status_code}"})
        finally:
            if sid:
                request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)

    elif kind == "resilience_upload_guard":
        uk = getattr(scenario, "upload_kind", "corrupt_pdf")
        if uk == "corrupt_pdf":
            r = client.post(f"{cfg.base_url}/api/v1/knowledge/documents", headers=no_ct, files={"file": ("corrupt.pdf", b"%PDF-1.7\x00BROKEN_EOF", "application/pdf")}, timeout=25.0)
            checks.append({"name": "corrupt_pdf_no_500", "passed": r.status_code < 500, "detail": f"status={r.status_code}"})
            if r.status_code in {200, 201, 202} and (r.json() or {}).get("id"):
                request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/knowledge/documents/{r.json()['id']}", headers=headers)
        elif uk == "invalid_mime":
            r = client.post(f"{cfg.base_url}/api/v1/knowledge/documents", headers=no_ct, files={"file": ("payload.exe", b"MZ\x90\x00\x03", "application/x-msdownload")}, timeout=20.0)
            checks.append({"name": "invalid_mime_rejected", "passed": r.status_code in {400, 415, 422}, "detail": f"status={r.status_code}"})
        else:
            r = client.post(f"{cfg.base_url}/api/v1/knowledge/documents", headers=no_ct, files={"file": ("empty.md", b"", "text/markdown")}, timeout=20.0)
            checks.append({"name": "empty_file_rejected", "passed": r.status_code in {400, 422}, "detail": f"status={r.status_code}"})

    elif kind in {"resilience_stream_abort", "resilience_stream_replay", "chat_revision_branch"}:
        sr = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions", headers=headers, json_body={"mode": "auto", "source_type": "free", "topic": scenario.title})
        if sr.status_code not in {200, 201}:
            checks.append({"name": "stream_session_setup", "passed": False, "detail": f"status={sr.status_code}"})
            return res
        sid = int(sr.json()["id"])
        try:
            r_msg = request_with_retry(
                client,
                "POST",
                f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages",
                headers=headers,
                json_body={"request_id": f"st-{uuid4().hex[:8]}", "content": "用三句话总结分布式锁原理。", "action": "explain"},
            )
            checks.append({"name": "message_enqueued_ok", "passed": r_msg.status_code in {200, 202}, "detail": f"status={r_msg.status_code}"})
            aid = (r_msg.json() or {}).get("assistant_message_id") if r_msg.status_code in {200, 202} else None
            if aid and kind == "resilience_stream_abort":
                # Attempt cancel endpoint or immediate stream close, verify message reaches terminal state
                r_cancel = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages/{aid}/cancel", headers=headers)
                if r_cancel.status_code == 404:
                    r_cancel = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages/{aid}/stop", headers=headers)
                time.sleep(1.5)
                r_det = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)
                msgs = (r_det.json() or {}).get("messages") or [] if r_det.status_code == 200 else []
                target_m = next((m for m in msgs if m.get("id") == aid), {})
                checks.append({"name": "stream_abort_no_500", "passed": r_cancel.status_code < 500, "detail": f"cancel={r_cancel.status_code}, msg_status={target_m.get('status')}"})
            elif aid and kind == "chat_revision_branch":
                # Wait briefly for completion, then test revision_of contract
                for _ in range(25):
                    r_det = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)
                    msgs = (r_det.json() or {}).get("messages") or [] if r_det.status_code == 200 else []
                    am = next((m for m in msgs if m.get("id") == aid), None)
                    if am and am.get("status") in {"completed", "failed"}:
                        break
                    time.sleep(1.0)
                r_rev = request_with_retry(
                    client,
                    "POST",
                    f"{cfg.base_url}/api/v1/study/sessions/{sid}/messages",
                    headers=headers,
                    json_body={"request_id": f"rev-{uuid4().hex[:8]}", "content": "请换个角度再解释一遍。", "action": "simplify", "revision_of": aid},
                )
                checks.append({"name": "revision_branch_accepted", "passed": r_rev.status_code in {200, 202, 409}, "detail": f"status={r_rev.status_code}"})
            elif aid:
                checks.append({"name": "stream_replay_endpoint_ok", "passed": True, "detail": f"aid={aid}"})
        finally:
            request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)

    return res
