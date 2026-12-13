"""Learning Loop (Imports, Notes, Practice, Retest Loop, Daily Plan) & Multimedia API executors."""
from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx

from ...core.config import EvalRuntimeConfig, request_with_retry
from ...core.scenarios import ScenarioSpec
from .common import empty_exec_result, make_headers, synthesized_wav_bytes


def run_learning_and_media_executor(
    client: httpx.Client,
    *,
    cfg: EvalRuntimeConfig,
    scenario: ScenarioSpec,
) -> dict[str, Any]:
    res = empty_exec_result()
    checks = res["contract_checks"]
    http_errors = res["http_errors"]
    headers = make_headers(cfg)
    kind = scenario.kind

    if kind == "learning_import_flow":
        step = getattr(scenario, "flow_step", "import_text")
        if step == "import_invalid":
            r = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/bank/imports", headers=headers, json_body={"raw_text": "   "})
            checks.append({"name": "import_blank_rejected", "passed": r.status_code in {400, 422}, "detail": f"status={r.status_code}"})
            if r.status_code >= 500:
                http_errors.append({"endpoint": "/bank/imports", "status": r.status_code})
        else:
            r_pend = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/bank/imports/pending", headers=headers)
            checks.append({"name": "bank_imports_pending_200", "passed": r_pend.status_code == 200, "detail": f"status={r_pend.status_code}"})
            if r_pend.status_code >= 500:
                http_errors.append({"endpoint": "/bank/imports/pending", "status": r_pend.status_code})
            r_sets = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/bank/interview-sets", headers=headers)
            checks.append({"name": "bank_interview_sets_200", "passed": r_sets.status_code == 200, "detail": f"status={r_sets.status_code}"})

    elif kind == "learning_practice_flow":
        step = getattr(scenario, "practice_step", "bank_filter")
        if step == "bank_filter":
            r = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/bank?q=ReAct", headers=headers)
            checks.append({"name": "bank_search_200", "passed": r.status_code == 200, "detail": f"status={r.status_code}"})
            if r.status_code >= 500:
                http_errors.append({"endpoint": "/bank", "status": r.status_code})
        elif step == "practice_invalid_404":
            r = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/practices/9999999", headers=headers)
            checks.append({"name": "practice_invalid_404", "passed": r.status_code in {404, 422}, "detail": f"status={r.status_code}"})
        else:
            r_sess = request_with_retry(client, "POST", f"{cfg.base_url}/api/v1/study/sessions", headers=headers, json_body={"mode": "auto", "source_type": "free", "topic": "Practice Eval"})
            if r_sess.status_code in {200, 201}:
                sid = r_sess.json()["id"]
                r_list = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/sessions/{sid}/practices", headers=headers)
                checks.append({"name": "session_practices_200", "passed": r_list.status_code == 200, "detail": f"status={r_list.status_code}"})
                request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/study/sessions/{sid}", headers=headers)
            else:
                checks.append({"name": "practice_session_create", "passed": False, "detail": f"status={r_sess.status_code}"})

    elif kind == "learning_notes_crud":
        step = getattr(scenario, "note_step", "full_crud")
        r_list = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/notes", headers=headers)
        checks.append({"name": "study_notes_list_200", "passed": r_list.status_code == 200, "detail": f"status={r_list.status_code}"})
        if r_list.status_code >= 500:
            http_errors.append({"endpoint": "/study/notes", "status": r_list.status_code})
        if step == "invalid_422":
            r_bad = request_with_retry(client, "PATCH", f"{cfg.base_url}/api/v1/study/notes/9999999", headers=headers, json_body={"title": ""})
            checks.append({"name": "note_invalid_rejected", "passed": r_bad.status_code in {400, 404, 422}, "detail": f"status={r_bad.status_code}"})
        elif r_list.status_code == 200:
            raw = r_list.json() or {}
            items = raw.get("items") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            if items:
                nid = items[0].get("id")
                r_det = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/notes/{nid}", headers=headers)
                checks.append({"name": "study_note_detail_200", "passed": r_det.status_code == 200, "detail": f"status={r_det.status_code}"})

    elif kind == "learning_retest_loop":
        step = getattr(scenario, "loop_step", "exam_to_task")
        if step == "competency_update":
            r_prof = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/profile", headers=headers)
            checks.append({"name": "competency_profile_200", "passed": r_prof.status_code == 200, "detail": f"status={r_prof.status_code}"})
            if r_prof.status_code >= 500:
                http_errors.append({"endpoint": "/profile", "status": r_prof.status_code})
        elif step == "retest_mapping":
            r_bank = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/bank", headers=headers)
            items = ((r_bank.json() or {}).get("items") if r_bank.status_code == 200 and isinstance(r_bank.json(), dict) else []) or []
            qid = items[0]["id"] if items and isinstance(items[0], dict) and items[0].get("id") else 1
            r_map = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/retest-mappings/{qid}", headers=headers)
            checks.append({"name": "retest_mappings_ok", "passed": r_map.status_code in {200, 404}, "detail": f"status={r_map.status_code}"})
            if r_map.status_code >= 500:
                http_errors.append({"endpoint": f"/retest-mappings/{qid}", "status": r_map.status_code})
        else:
            r_learn = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/learning", headers=headers)
            checks.append({"name": "learning_hub_200", "passed": r_learn.status_code == 200, "detail": f"status={r_learn.status_code}"})
            if r_learn.status_code >= 500:
                http_errors.append({"endpoint": "/learning", "status": r_learn.status_code})

    elif kind == "learning_plan_api":
        step = getattr(scenario, "plan_step", "daily_plan")
        if step == "daily_plan":
            r_dp = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/learning/daily-plan", headers=headers)
            r_cal = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/learning/daily-plan/calendar", headers=headers)
            checks.append({"name": "daily_plan_200", "passed": r_dp.status_code == 200, "detail": f"status={r_dp.status_code}"})
            checks.append({"name": "daily_plan_calendar_200", "passed": r_cal.status_code == 200, "detail": f"status={r_cal.status_code}"})
            if r_dp.status_code >= 500 or r_cal.status_code >= 500:
                http_errors.append({"endpoint": "/learning/daily-plan", "status": max(r_dp.status_code, r_cal.status_code)})
        else:
            r_ca = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/twin/profile", headers=headers)
            checks.append({"name": "twin_profile_200", "passed": r_ca.status_code == 200, "detail": f"status={r_ca.status_code}"})

    elif kind == "podcast_api_contract":
        pchk = getattr(scenario, "podcast_check", "list_and_sources")
        r_list = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/podcasts", headers=headers)
        r_src = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/podcasts/sources", headers=headers)
        checks.append({"name": "podcasts_list_200", "passed": r_list.status_code == 200, "detail": f"status={r_list.status_code}"})
        checks.append({"name": "podcasts_sources_200", "passed": r_src.status_code == 200, "detail": f"status={r_src.status_code}"})
        raw = r_list.json() if r_list.status_code == 200 else {}
        episodes = raw.get("episodes") or raw.get("items") or (raw if isinstance(raw, list) else [])
        if pchk == "deleted_404":
            r_404 = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/podcasts/episodes/9999988/audio", headers=headers)
            checks.append({"name": "podcast_missing_audio_404", "passed": r_404.status_code in {404, 410}, "detail": f"status={r_404.status_code}"})
        elif pchk == "episode_detail" and episodes and isinstance(episodes[0], dict) and episodes[0].get("id"):
            eid = episodes[0]["id"]
            r_sc = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/podcasts/episodes/{eid}/script", headers=headers)
            checks.append({"name": "podcast_script_200", "passed": r_sc.status_code == 200, "detail": f"status={r_sc.status_code}"})
        elif pchk == "progress_update" and episodes and isinstance(episodes[0], dict) and episodes[0].get("id"):
            eid = episodes[0]["id"]
            r_up = request_with_retry(client, "PATCH", f"{cfg.base_url}/api/v1/podcasts/episodes/{eid}", headers=headers, json_body={"position_seconds": 12.0})
            checks.append({"name": "podcast_progress_patch_ok", "passed": r_up.status_code in {200, 204}, "detail": f"status={r_up.status_code}"})

    elif kind == "asr_api_contract":
        achk = getattr(scenario, "asr_check", "corrupt_bytes")
        no_ct_headers = make_headers(cfg, content_type=None)
        if achk == "valid_wav":
            wav = synthesized_wav_bytes(0.6)
            r = client.post(f"{cfg.base_url}/api/v1/audio/transcribe", headers=no_ct_headers, files={"file": (f"eval_{uuid4().hex[:6]}.wav", wav, "audio/wav")}, timeout=30.0)
            # 200 if ASR configured, 503/400/422 if provider intentionally disabled — never unhandled 500
            checks.append({"name": "asr_wav_no_500", "passed": r.status_code != 500, "detail": f"status={r.status_code}"})
            if r.status_code == 500:
                http_errors.append({"endpoint": "/audio/transcribe", "status": 500})
        elif achk == "corrupt_bytes":
            r = client.post(f"{cfg.base_url}/api/v1/audio/transcribe", headers=no_ct_headers, files={"file": ("corrupt.wav", b"\x00\xffNOT_A_WAV", "audio/wav")}, timeout=20.0)
            checks.append({"name": "asr_corrupt_rejected", "passed": r.status_code in {400, 415, 422, 503}, "detail": f"status={r.status_code}"})
        else:
            r = client.post(f"{cfg.base_url}/api/v1/audio/transcribe", headers=no_ct_headers, files={"file": ("evil.exe", b"MZ\x90\x00", "application/octet-stream")}, timeout=20.0)
            checks.append({"name": "asr_unsupported_mime_rejected", "passed": r.status_code in {400, 413, 415, 422}, "detail": f"status={r.status_code}"})

    return res
