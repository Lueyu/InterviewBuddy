"""OpenAPI route contract guard: guarantees zero HTTP path/method drift during API v1 router splits."""
from __future__ import annotations

from app.main import app

EXPECTED_OPENAPI_ROUTES: dict[str, list[str]] = {
    "/api/v1/analysis-runs/{run_id}": [
        "GET"
    ],
    "/api/v1/analysis-runs/{run_id}/{action}": [
        "POST"
    ],
    "/api/v1/assessment-feedback": [
        "GET"
    ],
    "/api/v1/audio/capabilities": [
        "GET"
    ],
    "/api/v1/audio/speech": [
        "POST"
    ],
    "/api/v1/audio/transcribe": [
        "POST"
    ],
    "/api/v1/auth/claim-owner": [
        "POST"
    ],
    "/api/v1/auth/developer-tokens": [
        "GET",
        "POST"
    ],
    "/api/v1/auth/developer-tokens/{token_id}/revoke": [
        "POST"
    ],
    "/api/v1/auth/identities": [
        "GET"
    ],
    "/api/v1/auth/identities/{provider}": [
        "DELETE"
    ],
    "/api/v1/auth/login": [
        "POST"
    ],
    "/api/v1/auth/logout": [
        "POST"
    ],
    "/api/v1/auth/me": [
        "GET"
    ],
    "/api/v1/auth/oauth/{provider}/callback": [
        "GET"
    ],
    "/api/v1/auth/oauth/{provider}/start": [
        "GET"
    ],
    "/api/v1/auth/password": [
        "POST"
    ],
    "/api/v1/auth/pat-login": [
        "POST"
    ],
    "/api/v1/auth/providers": [
        "GET"
    ],
    "/api/v1/auth/recover": [
        "POST"
    ],
    "/api/v1/auth/register": [
        "POST"
    ],
    "/api/v1/authored": [
        "GET"
    ],
    "/api/v1/authored/{doc_path}": [
        "GET",
        "PUT"
    ],
    "/api/v1/bank": [
        "GET"
    ],
    "/api/v1/bank/curation/admitted": [
        "GET"
    ],
    "/api/v1/bank/curation/filtered": [
        "GET"
    ],
    "/api/v1/bank/curation/{trace_id}/feedback": [
        "POST"
    ],
    "/api/v1/bank/experienced": [
        "GET"
    ],
    "/api/v1/bank/export": [
        "GET"
    ],
    "/api/v1/bank/imports": [
        "POST"
    ],
    "/api/v1/bank/imports/pending": [
        "GET"
    ],
    "/api/v1/bank/imports/upload": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}": [
        "GET"
    ],
    "/api/v1/bank/imports/{import_id}/approve": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}/interview-sets": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}/interview-sets/{set_id}/paper": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}/items/{item_id}/answer": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}/items/{item_id}/reject": [
        "POST"
    ],
    "/api/v1/bank/imports/{import_id}/items/{item_id}/review": [
        "POST"
    ],
    "/api/v1/bank/interview-sets": [
        "GET"
    ],
    "/api/v1/bank/packs/import": [
        "POST"
    ],
    "/api/v1/bank/packs/import/upload": [
        "POST"
    ],
    "/api/v1/bank/questions/{short_code}": [
        "PATCH"
    ],
    "/api/v1/bank/questions/{short_code}/answer": [
        "POST"
    ],
    "/api/v1/bank/questions/{short_code}/merge": [
        "POST"
    ],
    "/api/v1/bank/{short_code}": [
        "GET"
    ],
    "/api/v1/benchmark": [
        "GET"
    ],
    "/api/v1/benchmark/jd": [
        "POST"
    ],
    "/api/v1/benchmark/jds": [
        "GET"
    ],
    "/api/v1/benchmark/jds/{jd_id}": [
        "PATCH"
    ],
    "/api/v1/benchmark/skills": [
        "PUT"
    ],
    "/api/v1/benchmark/skills/targets": [
        "PATCH"
    ],
    "/api/v1/captures": [
        "POST"
    ],
    "/api/v1/captures/commit": [
        "POST"
    ],
    "/api/v1/captures/screenshots": [
        "POST"
    ],
    "/api/v1/captures/{capture_id}": [
        "GET"
    ],
    "/api/v1/config-actions/audit": [
        "GET"
    ],
    "/api/v1/config-actions/audit/{audit_id}/undo": [
        "POST"
    ],
    "/api/v1/dashboard": [
        "GET"
    ],
    "/api/v1/devices": [
        "GET"
    ],
    "/api/v1/devices/approvals/pending": [
        "GET"
    ],
    "/api/v1/devices/approvals/{approval_id}/decide": [
        "POST"
    ],
    "/api/v1/devices/byok": [
        "GET"
    ],
    "/api/v1/devices/heartbeat": [
        "POST"
    ],
    "/api/v1/devices/pair/complete": [
        "POST"
    ],
    "/api/v1/devices/pair/start": [
        "POST"
    ],
    "/api/v1/devices/rpc": [
        "POST"
    ],
    "/api/v1/devices/source-policy": [
        "GET",
        "PATCH"
    ],
    "/api/v1/devices/tasks": [
        "GET",
        "POST"
    ],
    "/api/v1/devices/tasks/next": [
        "GET"
    ],
    "/api/v1/devices/tasks/{task_id}": [
        "GET"
    ],
    "/api/v1/devices/tasks/{task_id}/cancel": [
        "POST"
    ],
    "/api/v1/devices/tasks/{task_id}/complete": [
        "POST"
    ],
    "/api/v1/devices/tasks/{task_id}/fail": [
        "POST"
    ],
    "/api/v1/devices/tasks/{task_id}/progress": [
        "POST"
    ],
    "/api/v1/devices/tasks/{task_id}/reject": [
        "POST"
    ],
    "/api/v1/devices/{device_id}/byok-consent": [
        "PATCH"
    ],
    "/api/v1/devices/{device_id}/plugins": [
        "GET"
    ],
    "/api/v1/devices/{device_id}/plugins/{plugin_id}": [
        "PATCH"
    ],
    "/api/v1/devices/{device_id}/revoke": [
        "POST"
    ],
    "/api/v1/exams": [
        "GET",
        "POST"
    ],
    "/api/v1/exams/history": [
        "GET"
    ],
    "/api/v1/exams/{exam_id}": [
        "GET"
    ],
    "/api/v1/exams/{exam_id}/abort": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/answers": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/questions/{exam_question_id}/feedback": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/questions/{order_no}/run-code": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/report": [
        "GET"
    ],
    "/api/v1/exams/{exam_id}/report/deep": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/rescore": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/shadow-review": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/shadow-reviews": [
        "GET"
    ],
    "/api/v1/exams/{exam_id}/start": [
        "POST"
    ],
    "/api/v1/exams/{exam_id}/submit": [
        "POST"
    ],
    "/api/v1/feedback/snapshot": [
        "POST"
    ],
    "/api/v1/knowledge/documents": [
        "GET",
        "POST"
    ],
    "/api/v1/knowledge/documents/{document_id}": [
        "DELETE",
        "GET"
    ],
    "/api/v1/knowledge/documents/{document_id}/diagnostics": [
        "GET"
    ],
    "/api/v1/knowledge/documents/{document_id}/retry": [
        "POST"
    ],
    "/api/v1/knowledge/sandbox-query": [
        "POST"
    ],
    "/api/v1/knowledge/summary": [
        "GET"
    ],
    "/api/v1/learning": [
        "GET"
    ],
    "/api/v1/learning/activities/{activity_id}/assistance": [
        "POST"
    ],
    "/api/v1/learning/activities/{activity_id}/submissions": [
        "POST"
    ],
    "/api/v1/learning/daily-plan": [
        "GET",
        "PUT"
    ],
    "/api/v1/learning/daily-plan/calendar": [
        "GET"
    ],
    "/api/v1/learning/daily-plan/evidence": [
        "POST"
    ],
    "/api/v1/learning/daily-plan/natural": [
        "POST"
    ],
    "/api/v1/learning/daily-plan/reschedule": [
        "POST"
    ],
    "/api/v1/learning/retests/schedule": [
        "POST"
    ],
    "/api/v1/learning/submissions/{submission_id}": [
        "GET"
    ],
    "/api/v1/learning/submissions/{submission_id}/retry": [
        "POST"
    ],
    "/api/v1/learning/tasks": [
        "POST"
    ],
    "/api/v1/learning/tasks/{task_id}": [
        "GET"
    ],
    "/api/v1/learning/tasks/{task_id}/complete": [
        "POST"
    ],
    "/api/v1/learning/tasks/{task_id}/content": [
        "GET"
    ],
    "/api/v1/learning/tasks/{task_id}/help": [
        "POST"
    ],
    "/api/v1/learning/tasks/{task_id}/path": [
        "GET"
    ],
    "/api/v1/learning/tasks/{task_id}/prepare": [
        "POST"
    ],
    "/api/v1/learning/tasks/{task_id}/retest": [
        "POST"
    ],
    "/api/v1/learning/tasks/{task_id}/start": [
        "POST"
    ],
    "/api/v1/library/summary": [
        "GET"
    ],
    "/api/v1/mcp/tokens": [
        "GET",
        "POST"
    ],
    "/api/v1/mcp/tokens/{token_id}/revoke": [
        "POST"
    ],
    "/api/v1/memory": [
        "GET",
        "POST"
    ],
    "/api/v1/memory-candidates": [
        "GET"
    ],
    "/api/v1/memory-candidates/review": [
        "POST"
    ],
    "/api/v1/memory/cleanup-auto": [
        "POST"
    ],
    "/api/v1/memory/cleanup-noise": [
        "POST"
    ],
    "/api/v1/memory/dream-reports/latest": [
        "GET"
    ],
    "/api/v1/memory/dream/run": [
        "POST"
    ],
    "/api/v1/memory/export": [
        "GET"
    ],
    "/api/v1/memory/import-dialog": [
        "POST"
    ],
    "/api/v1/memory/import-diff": [
        "POST"
    ],
    "/api/v1/memory/{item_id}": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/memory/{item_id}/confirm": [
        "POST"
    ],
    "/api/v1/memory/{item_id}/correct": [
        "POST"
    ],
    "/api/v1/memory/{item_id}/dismiss": [
        "POST"
    ],
    "/api/v1/memory/{item_id}/rollback": [
        "POST"
    ],
    "/api/v1/observatory": [
        "GET"
    ],
    "/api/v1/observatory/agents": [
        "GET"
    ],
    "/api/v1/observatory/decisions": [
        "GET"
    ],
    "/api/v1/observatory/events": [
        "GET"
    ],
    "/api/v1/observatory/traces": [
        "GET"
    ],
    "/api/v1/observatory/traces/{trace_id}": [
        "GET"
    ],
    "/api/v1/observatory/traces/{trace_id}/otlp": [
        "GET"
    ],
    "/api/v1/onboarding/starter-pack": [
        "GET"
    ],
    "/api/v1/onboarding/starter-pack/generate": [
        "POST"
    ],
    "/api/v1/onboarding/state": [
        "GET",
        "PATCH"
    ],
    "/api/v1/ops/alerts": [
        "GET"
    ],
    "/api/v1/ops/checkpoints": [
        "GET"
    ],
    "/api/v1/ops/checkpoints/": [
        "GET"
    ],
    "/api/v1/ops/checkpoints/{checkpoint_id}": [
        "GET"
    ],
    "/api/v1/ops/checkpoints/{checkpoint_id}/fork": [
        "POST"
    ],
    "/api/v1/ops/checkpoints/{checkpoint_id}/resume": [
        "POST"
    ],
    "/api/v1/ops/cognitive/health": [
        "GET"
    ],
    "/api/v1/ops/diagnostics": [
        "GET"
    ],
    "/api/v1/ops/diagnostics/analytics": [
        "GET"
    ],
    "/api/v1/ops/diagnostics/export": [
        "GET"
    ],
    "/api/v1/ops/diagnostics/{diag_id}": [
        "GET"
    ],
    "/api/v1/ops/diagnostics/{diag_id}/export": [
        "GET"
    ],
    "/api/v1/ops/eval/calibration": [
        "POST"
    ],
    "/api/v1/ops/eval/cases/{case_id}": [
        "GET"
    ],
    "/api/v1/ops/eval/feedback-snapshots": [
        "GET"
    ],
    "/api/v1/ops/eval/feedback-snapshots/{snapshot_id}": [
        "PATCH"
    ],
    "/api/v1/ops/eval/overview": [
        "GET"
    ],
    "/api/v1/ops/eval/runs": [
        "POST"
    ],
    "/api/v1/ops/eval/runs/{run_id}": [
        "GET"
    ],
    "/api/v1/ops/eval/tickets/export-tasks": [
        "POST"
    ],
    "/api/v1/ops/eval/tickets/{ticket_code}": [
        "GET",
        "PATCH"
    ],
    "/api/v1/ops/eval/tickets/{ticket_code}/promote": [
        "POST"
    ],
    "/api/v1/ops/eval/workspace/model": [
        "PUT"
    ],
    "/api/v1/ops/eval/workspace/reset": [
        "POST"
    ],
    "/api/v1/ops/harness/triage": [
        "GET"
    ],
    "/api/v1/ops/health": [
        "GET"
    ],
    "/api/v1/ops/http-errors": [
        "GET"
    ],
    "/api/v1/ops/metrics/recent": [
        "GET"
    ],
    "/api/v1/ops/metrics/summary": [
        "GET"
    ],
    "/api/v1/ops/rsi/experiments": [
        "GET",
        "POST"
    ],
    "/api/v1/ops/rsi/experiments/{exp_id}/transition": [
        "POST"
    ],
    "/api/v1/ops/rsi/ledger": [
        "GET"
    ],
    "/api/v1/ops/rsi/overview": [
        "GET"
    ],
    "/api/v1/ops/rsi/pull": [
        "GET"
    ],
    "/api/v1/ops/system/stability": [
        "GET"
    ],
    "/api/v1/ops/traces": [
        "GET"
    ],
    "/api/v1/ops/traces/{trace_ref}": [
        "GET"
    ],
    "/api/v1/ops/trajectories": [
        "GET"
    ],
    "/api/v1/ops/trajectories/": [
        "GET"
    ],
    "/api/v1/ops/trajectories/{trajectory_id}": [
        "GET"
    ],
    "/api/v1/ops/trajectories/{trajectory_id}/fork": [
        "POST"
    ],
    "/api/v1/ops/trajectories/{trajectory_id}/replay": [
        "POST"
    ],
    "/api/v1/packs": [
        "GET"
    ],
    "/api/v1/packs/overlay/active": [
        "GET",
        "PUT"
    ],
    "/api/v1/packs/overlay/reset": [
        "POST"
    ],
    "/api/v1/packs/{pack_id}": [
        "GET"
    ],
    "/api/v1/podcasts": [
        "GET"
    ],
    "/api/v1/podcasts/commute": [
        "POST"
    ],
    "/api/v1/podcasts/episodes/{episode_id}": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/podcasts/episodes/{episode_id}/audio": [
        "GET"
    ],
    "/api/v1/podcasts/episodes/{episode_id}/regenerate-stream": [
        "POST"
    ],
    "/api/v1/podcasts/episodes/{episode_id}/retry": [
        "POST"
    ],
    "/api/v1/podcasts/episodes/{episode_id}/script": [
        "GET"
    ],
    "/api/v1/podcasts/episodes/{episode_id}/synthesize": [
        "POST"
    ],
    "/api/v1/podcasts/import": [
        "POST"
    ],
    "/api/v1/podcasts/playlists": [
        "POST"
    ],
    "/api/v1/podcasts/playlists/{playlist_id}": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/podcasts/sources": [
        "GET"
    ],
    "/api/v1/product-feedback": [
        "POST"
    ],
    "/api/v1/profile": [
        "GET"
    ],
    "/api/v1/profile/{skill_key}": [
        "GET"
    ],
    "/api/v1/project-autopilot/settings": [
        "GET",
        "PUT"
    ],
    "/api/v1/project-cards": [
        "GET"
    ],
    "/api/v1/project-cards/import": [
        "POST"
    ],
    "/api/v1/project-cards/{card_pk}": [
        "GET"
    ],
    "/api/v1/projects": [
        "GET",
        "POST"
    ],
    "/api/v1/projects/github-repos": [
        "GET"
    ],
    "/api/v1/projects/import-text": [
        "POST"
    ],
    "/api/v1/projects/scan-ephemeral-upload": [
        "POST"
    ],
    "/api/v1/projects/scan-url": [
        "POST"
    ],
    "/api/v1/projects/{project_id}": [
        "DELETE",
        "GET"
    ],
    "/api/v1/projects/{project_id}/ai-scan": [
        "POST"
    ],
    "/api/v1/projects/{project_id}/analyses": [
        "GET",
        "POST"
    ],
    "/api/v1/projects/{project_id}/analyses/{analysis_id}": [
        "GET"
    ],
    "/api/v1/projects/{project_id}/analyses/{analysis_id}/run": [
        "POST"
    ],
    "/api/v1/projects/{project_id}/check-updates": [
        "POST"
    ],
    "/api/v1/projects/{project_id}/dossier": [
        "GET"
    ],
    "/api/v1/projects/{project_id}/findings": [
        "GET"
    ],
    "/api/v1/projects/{project_id}/memory-candidates": [
        "GET"
    ],
    "/api/v1/projects/{project_id}/profile": [
        "PATCH"
    ],
    "/api/v1/projects/{project_id}/reanalyze": [
        "POST"
    ],
    "/api/v1/projects/{project_id}/report": [
        "GET"
    ],
    "/api/v1/projects/{project_id}/resync": [
        "POST"
    ],
    "/api/v1/projects/{project_id}/scans": [
        "GET"
    ],
    "/api/v1/question-generation": [
        "GET",
        "POST"
    ],
    "/api/v1/question-generation/suggestions": [
        "GET"
    ],
    "/api/v1/question-generation/{task_id}": [
        "GET"
    ],
    "/api/v1/question-generation/{task_id}/items/{item_id}": [
        "PATCH"
    ],
    "/api/v1/question-generation/{task_id}/result": [
        "POST"
    ],
    "/api/v1/question-generation/{task_id}/run": [
        "POST"
    ],
    "/api/v1/retest-mappings/{question_id}": [
        "GET"
    ],
    "/api/v1/retest-mappings/{question_id}/{criterion_id}": [
        "DELETE",
        "PUT"
    ],
    "/api/v1/runtime/capabilities": [
        "GET"
    ],
    "/api/v1/runtime/storage-quota": [
        "GET"
    ],
    "/api/v1/runtime/storage-quota/archive-sessions": [
        "POST"
    ],
    "/api/v1/sandbox/status": [
        "GET"
    ],
    "/api/v1/sandbox/verify": [
        "POST"
    ],
    "/api/v1/settings/account": [
        "PATCH"
    ],
    "/api/v1/settings/agent-md": [
        "GET",
        "PUT"
    ],
    "/api/v1/settings/agent-md/undo": [
        "POST"
    ],
    "/api/v1/settings/asr": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/asr/test": [
        "POST"
    ],
    "/api/v1/settings/authored-skills": [
        "GET"
    ],
    "/api/v1/settings/authored-skills/{skill_name}": [
        "DELETE",
        "PUT"
    ],
    "/api/v1/settings/cloud-byok-cleanup": [
        "DELETE"
    ],
    "/api/v1/settings/export": [
        "GET"
    ],
    "/api/v1/settings/gitcode": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/github": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/llm": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/llm-runtime": [
        "GET",
        "PUT"
    ],
    "/api/v1/settings/llm-sharing": [
        "GET",
        "PUT"
    ],
    "/api/v1/settings/llm/readiness": [
        "GET"
    ],
    "/api/v1/settings/llm/test": [
        "POST"
    ],
    "/api/v1/settings/local-byok/test": [
        "POST"
    ],
    "/api/v1/settings/models": [
        "GET"
    ],
    "/api/v1/settings/models/providers/{provider_id}": [
        "DELETE",
        "PUT"
    ],
    "/api/v1/settings/models/routing": [
        "PUT"
    ],
    "/api/v1/settings/overview": [
        "GET"
    ],
    "/api/v1/settings/rag": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/rag/test": [
        "POST"
    ],
    "/api/v1/settings/tts": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/tts/test": [
        "POST"
    ],
    "/api/v1/settings/web-search": [
        "GET",
        "PATCH"
    ],
    "/api/v1/settings/workspace": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/settings/workspace-github": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/workspace-llm": [
        "DELETE",
        "GET",
        "PUT"
    ],
    "/api/v1/settings/workspace-llm/test": [
        "POST"
    ],
    "/api/v1/settings/workspaces": [
        "GET",
        "POST"
    ],
    "/api/v1/settings/workspaces/personal": [
        "POST"
    ],
    "/api/v1/settings/workspaces/{workspace_id}": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/study/cards": [
        "GET"
    ],
    "/api/v1/study/cards/{card_id}": [
        "DELETE",
        "PATCH"
    ],
    "/api/v1/study/cards/{card_id}/reveal": [
        "POST"
    ],
    "/api/v1/study/cards/{card_id}/review": [
        "POST"
    ],
    "/api/v1/study/curriculum": [
        "GET"
    ],
    "/api/v1/study/curriculum/author-runners": [
        "GET"
    ],
    "/api/v1/study/curriculum/author-tasks": [
        "GET",
        "POST"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}": [
        "GET"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}/cancel": [
        "POST"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}/claim": [
        "POST"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}/events": [
        "GET"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}/pack": [
        "GET"
    ],
    "/api/v1/study/curriculum/author-tasks/{task_id}/submit": [
        "POST"
    ],
    "/api/v1/study/curriculum/import": [
        "POST"
    ],
    "/api/v1/study/curriculum/notes/{note_id}/patch-from-exam": [
        "POST"
    ],
    "/api/v1/study/curriculum/notes/{note_id}/patch-plan": [
        "GET"
    ],
    "/api/v1/study/curriculum/progress": [
        "GET"
    ],
    "/api/v1/study/note-jobs/{job_id}": [
        "GET"
    ],
    "/api/v1/study/note-jobs/{job_id}/retry": [
        "POST"
    ],
    "/api/v1/study/notes": [
        "GET"
    ],
    "/api/v1/study/notes/{note_id}": [
        "GET",
        "PATCH"
    ],
    "/api/v1/study/notes/{note_id}/cards": [
        "POST"
    ],
    "/api/v1/study/notes/{note_id}/explorable": [
        "GET"
    ],
    "/api/v1/study/notes/{note_id}/personal-notes": [
        "PATCH"
    ],
    "/api/v1/study/notes/{note_id}/versions/{version_id}": [
        "GET"
    ],
    "/api/v1/study/practices/{practice_id}": [
        "GET"
    ],
    "/api/v1/study/practices/{practice_id}/answers": [
        "POST"
    ],
    "/api/v1/study/practices/{practice_id}/assistance": [
        "POST"
    ],
    "/api/v1/study/practices/{practice_id}/retest": [
        "GET",
        "POST"
    ],
    "/api/v1/study/practices/{practice_id}/skip": [
        "POST"
    ],
    "/api/v1/study/sessions": [
        "GET",
        "POST"
    ],
    "/api/v1/study/sessions/question/{question_id}": [
        "GET"
    ],
    "/api/v1/study/sessions/{session_id}": [
        "DELETE",
        "GET",
        "PATCH"
    ],
    "/api/v1/study/sessions/{session_id}/authorized-folder": [
        "DELETE",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/import-materials": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/import-staging": [
        "GET",
        "PATCH"
    ],
    "/api/v1/study/sessions/{session_id}/import-staging/commit": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/interview-question": [
        "GET",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/interview-workflow": [
        "PATCH"
    ],
    "/api/v1/study/sessions/{session_id}/mastery-gate/abort": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/mastery-gate/peek": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/mastery-gate/start": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/messages": [
        "DELETE",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/messages/{message_id}/feedback": [
        "DELETE",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/messages/{message_id}/interrupt": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/messages/{message_id}/retry": [
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/messages/{message_id}/stream": [
        "GET"
    ],
    "/api/v1/study/sessions/{session_id}/messages/{message_id}/tool-calls/{tool_call_id}/output": [
        "GET"
    ],
    "/api/v1/study/sessions/{session_id}/note-jobs": [
        "GET",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/practices": [
        "GET",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/side-threads": [
        "GET",
        "POST"
    ],
    "/api/v1/study/sessions/{session_id}/side-threads/{side_session_id}": [
        "DELETE"
    ],
    "/api/v1/study/sessions/{session_id}/synthesize-note": [
        "POST"
    ],
    "/api/v1/study/skills": [
        "GET"
    ],
    "/api/v1/tasks": [
        "GET"
    ],
    "/api/v1/tasks/errors/clear": [
        "POST"
    ],
    "/api/v1/tasks/errors/report": [
        "POST"
    ],
    "/api/v1/tasks/import-interview-notes": [
        "POST"
    ],
    "/api/v1/tasks/live-exam": [
        "POST"
    ],
    "/api/v1/tasks/{task_id}": [
        "DELETE",
        "GET"
    ],
    "/api/v1/tasks/{task_id}/cancel": [
        "POST"
    ],
    "/api/v1/tasks/{task_id}/retry": [
        "POST"
    ],
    "/api/v1/tasks/{task_id}/stream": [
        "GET"
    ],
    "/api/v1/telemetry/events": [
        "POST"
    ],
    "/api/v1/telemetry/summary": [
        "GET"
    ],
    "/api/v1/tool-invocations": [
        "GET"
    ],
    "/api/v1/tool-invocations/{invocation_id}/approve": [
        "POST"
    ],
    "/api/v1/tool-invocations/{invocation_id}/reject": [
        "POST"
    ],
    "/api/v1/twin/agent-md": [
        "PUT"
    ],
    "/api/v1/twin/agent-md/undo": [
        "POST"
    ],
    "/api/v1/twin/cold-start": [
        "POST"
    ],
    "/api/v1/twin/facts/correct": [
        "POST"
    ],
    "/api/v1/twin/habits/{memory_id}/dismiss": [
        "POST"
    ],
    "/api/v1/twin/jd-battleground": [
        "POST"
    ],
    "/api/v1/twin/profile": [
        "GET"
    ],
    "/api/v1/twin/projects/{project_id}/narratives": [
        "GET"
    ],
    "/api/v1/twin/resume": [
        "DELETE"
    ],
    "/api/v1/twin/resume/commit": [
        "POST"
    ],
    "/api/v1/twin/resume/parse-preview": [
        "POST"
    ],
    "/api/v1/twin/retake": [
        "POST"
    ],
    "/api/v1/voice-companion/sessions": [
        "POST"
    ],
    "/api/v1/voice-companion/sessions/{session_id}/finish-note": [
        "POST"
    ],
    "/api/v1/voice-mock/by-exam/{exam_id}/report": [
        "GET"
    ],
    "/api/v1/voice-mock/current": [
        "GET"
    ],
    "/api/v1/voice-mock/start": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/confirm-transcript": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/extend": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/finish": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/pause": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/regenerate-report": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/report": [
        "GET"
    ],
    "/api/v1/voice-mock/{session_id}/resume": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/retest-batch": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/status": [
        "GET"
    ],
    "/api/v1/voice-mock/{session_id}/stuck": [
        "POST"
    ],
    "/api/v1/voice-mock/{session_id}/turn": [
        "POST"
    ],
    "/healthz": [
        "GET"
    ],
    "/install.ps1": [
        "GET"
    ],
    "/install.sh": [
        "GET"
    ],
    "/mcp": [
        "DELETE",
        "GET",
        "POST"
    ],
    "/readyz": [
        "GET"
    ]
}


def test_api_v1_openapi_routes_exact_parity() -> None:
    schema = app.openapi()
    actual = {
        path: sorted(m.upper() for m in ops.keys() if m.lower() in ("get", "post", "put", "patch", "delete"))
        for path, ops in sorted(schema["paths"].items())
    }
    missing = {p: ms for p, ms in EXPECTED_OPENAPI_ROUTES.items() if p not in actual}
    extra = {p: ms for p, ms in actual.items() if p not in EXPECTED_OPENAPI_ROUTES}
    mismatched = {
        p: {"expected": EXPECTED_OPENAPI_ROUTES[p], "actual": actual[p]}
        for p in sorted(set(EXPECTED_OPENAPI_ROUTES) & set(actual))
        if EXPECTED_OPENAPI_ROUTES[p] != actual[p]
    }
    assert not missing and not extra and not mismatched, (
        f"OpenAPI route drift detected! missing={missing} extra={extra} mismatched={mismatched}"
    )
