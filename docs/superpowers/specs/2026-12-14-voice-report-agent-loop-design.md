# Mobile Voice Interview Battle Report & Closed-Loop Agent Capability Sync Design

Date: 2026-12-14  
Branch: `feat/voice-report-agent-loop` (branched from `origin/dev` `84af5cb`)

## 1. Problem Statement & Core Goal

After completing a mobile voice mock interview (`VoiceCallPod`), users currently receive only an unscored stub (`"练习已完成 — 本场为练习，未做独立测评，不更新能力画像"`), with:
1. No structured diagnostic report, no dimension/skill breakdown, no per-question evaluation, and no grounded 90-second improved scripts.
2. Completed voice mocks filtered out of `/exam` recent history (`attempt.kind !== 'voice_mock'`), making past voice interviews impossible to reopen.
3. Zero grounding of the voice interview itself in the user's real Projects (`Project` / `ProjectCard`), Active JD (`JdSource`), Knowledge Base RAG documents (`KnowledgeDocument` / `SearchChunk`), Long-Term Memories (`MemoryItem`), and Competency Gaps (`SkillState`).
4. Zero sync of voice interview outcomes back into the user's Agent brain (`MemoryItem`, `KnowledgeLink`, `Evidence`, `LearningTask`, `ProfileCard`, `/twin`, and `/chat` review context), so the Agent cannot progressively coach the user from weak points to mastery.

## 2. Production Runtime Reality Check (4-Point Veto Gate)

- **Network & Egress (Mainland China 2vCPU/2GB Aliyun ECS)**: Uses only the workspace's configured LLM provider via `resolve_effective_llm_config` + `AgentAdapter`. Zero overseas scraping or GitHub egress required.
- **Security & Privacy Trust Boundary**: All transcripts pass through `scrub_chat_secrets` before persistence/LLM calls. All DB queries, memories, links, evidence, tasks, and RAG lookups are strictly scoped to `workspace_id`. Demo workspace remains strictly read-only.
- **Hardware / Latency / Cost Fit**: Single structured LLM report call (`thinking="disabled"`, `max_tokens=3200`, timeout `45s`) + read-only `retrieve_knowledge_v2(allow_llm_rewrite=False)` which gracefully degrades to PostgreSQL BM25 when `RAG_DISABLE_LOCAL_ONNX=1`. Zero new dependencies and zero DB schema migrations.
- **Local vs Cloud Ownership**: Fully cloud-native and compatible with both ECS Cloud and Local Mode.

## 3. End-to-End Closed-Loop Architecture

```text
[Workspace Knowledge Ecosystem]
  Projects & ProjectCards + RAG Knowledge Base + Long-Term Memory + Active JD + Skill Gaps + Delivery Habits
            │
            ▼ (1. Pre-Interview Grounding: voice_mock_grounding.py)
  Personalized Voice Mock Agenda & Context-Aware Follow-Up Probing (voice_mock_workflow.py + voice_interviewer.py)
            │
            ▼ (2. Real-LLM Structured Diagnostic Engine: voice_mock_report.py)
  Single-Pass Structured Report (overall_score, readiness_level, 5 dimensions, workspace skill_assessments,
  per-question review + grounded 90s scripts, JD alignment, RAG doc references, project alignment, coaching plan)
  • Real LLM succeeds -> generation_mode="llm", tokens_used > 0, model_id recorded
  • No key / quota / error -> generation_mode="degraded_no_llm" (NO fake score, explicit recovery CTA + regenerate endpoint)
            │
            ▼ (3. Atomic Idempotent 6-Way Sync: voice_mock_sync.py)
  1) Evidence(kind="VOICE_MOCK_ASSESSMENT") per evaluated skill (distinct from closed-book EXAM_ANSWER)
  2) MemoryItem upserts (KnowledgeGapSignal / LearningObservation / ProjectIssue, source="voice_mock_report", deterministic slot_key)
  3) Delivery Habits via record_habit_turn_observation()
  4) KnowledgeLink 1-hop graph edges: memory -> skill / project / knowledge_doc / question
  5) LearningTask drills (kind="PRACTICE", source_exam_id=exam.id) for top weak skills
  6) Exam.summary + Exam.score (only when generation_mode="llm" and valid_answer_count > 0)
            │
            ▼ (4. Agent Brain & Twin Consumption)
  • ProfileCard (【真实战力】): surfaces latest [语音模拟] readiness + weak skills + strengths (KV-Cache stable prefix)
  • Auto-Recall (auto_recall.py): surfaces mid-session voice_mock_report deltas + expands 1-hop KnowledgeLinks to RAG docs/projects/skills
  • Chat Review Context (exam_context.py + turn_loader.py): /chat?report=<exam_id> loads full Voice Battle Report + targeted RAG chunks + project dossiers
  • Twin Profile (/twin): displays synced voice capability diagnostics alongside memories, habits, and JD battleground
  • Exam History (/exam & /exam/:id/report): persists and reopens every voice mock battle report
```

## 4. Assessment Integrity & Anti-Fake Invariants

- Closed-book `SkillState` computation (`competency.py`) continues to count ONLY `Evidence(kind="EXAM_ANSWER")` with `independent=True`.
- Voice mock publishes `Evidence(kind="VOICE_MOCK_ASSESSMENT")` — transparently labeled as voice mock diagnostics in `/api/v1/profile`, `ProfileCard`, and `/twin`, never pretending to be closed-book written exam credit.
- When no LLM credentials exist or evaluation fails, `generation_mode="degraded_no_llm"`, `score=None`, zero synthetic scores, and zero evidence published (`test_voice_practice_boundary.py` preserved).
- `POST /api/v1/voice-mock/{session_id}/regenerate-report` allows idempotent re-generation if a session finished while LLM was temporarily unavailable.

## 5. Module Decomposition (Strict DAG & <= 550-Line Ceiling)

1. `server/app/domains/study/voice_mock_grounding.py` (new, ~210 lines)
   - Loads workspace Projects/ProjectCards, Active JD, SkillState gaps, active `KnowledgeGapSignal` memories, and top RAG `KnowledgeDocument` summaries.
   - Produces prioritized calibration skill keys, personalized opening agenda prompts, and a sanitized `candidate_context` (never leaking secrets, rubrics, or private notes) for `voice_interviewer.py`.
2. `server/app/domains/study/voice_mock_report.py` (new, ~340 lines)
   - Assembles answered turns + calibration answers + workspace skills + projects + active JD + targeted RAG retrieval (`retrieve_knowledge_v2`, `allow_llm_rewrite=False`).
   - Executes real structured LLM evaluation via `run_structured_completion` into strict Pydantic schema `VoiceReportEval`.
   - Enforces grounded citations (project chips / RAG doc IDs) and explicit `generation_mode: "llm" | "degraded_no_llm"`.
3. `server/app/domains/study/voice_mock_sync.py` (new, ~260 lines)
   - Idempotently writes `Evidence(kind="VOICE_MOCK_ASSESSMENT")`, `MemoryItem` (`KnowledgeGapSignal`, `LearningObservation`, `ProjectIssue`), `KnowledgeLink` 1-hop graph edges (`tests_skill`, `about_project`, `derived_from`, `evidences`), `delivery_habits`, and `LearningTask` practice drills.
   - Returns concise `agent_sync` summary receipt.
4. Updates to existing modules (minimal targeted diffs):
   - `server/app/ai/harness/workflow/voice_interviewer.py`: accept optional sanitized `candidate_context` (read-only prompt guidance for grounded follow-up probing).
   - `server/app/domains/study/voice_session.py`: forward sanitized `candidate_context` from `vm` to `interview_voice_turn`.
   - `server/app/domains/study/voice_mock_workflow.py`: integrate grounding at `start`, real-LLM report + sync at `confirm_transcript` (and new `regenerate_report` action), store report in `Exam.summary` / `Exam.score` when `generation_mode="llm"`.
   - `server/app/api/v1/voice_mock.py`: add `POST /{session_id}/regenerate-report` and `GET /by-exam/{exam_id}/report`.
   - `server/app/domains/learning/profile_card.py`: include latest synced voice mock capability diagnosis (`[语音模拟]`) inside `【真实战力】` block within the 1200-token budget.
   - `server/app/ai/harness/context/auto_recall.py`: surface mid-session `source="voice_mock_report"` updates in `mid_session_updates`.
   - `server/app/domains/study/exam_context.py` & `server/app/domains/study/chat/turn_loader.py` & `server/app/domains/study/coach_contract.py`: load full Voice Battle Report + linked RAG knowledge chunks when reviewing a voice mock in Chat, and add progressive non-expert-friendly coaching guidance to `DUAL_MODE_COACH_CONTRACT`.
   - `server/app/api/v1/profile.py` & `server/app/api/v1/twin.py`: expose `voice_signal` / `latest_voice_report` metadata for UI visibility.

## 6. UI & Seam Contract (`VoiceBattleReportView` + History + Twin)

- **Visual System**: Warm Xuan-Paper Day (`#f6f3ec` / `#fffefa` / `#1c1a17` / `#a8382b` / `#216e4e`) & Pine-Soot Chalk Night (`#141311` / `#201e1a` / `#f2efe9` / `#e47c70` / `#5ec295`), zero AI-slop, zero raw internal enum leaks (`ready` -> `可冲击面试`, `almost_ready` -> `接近达标`, `needs_work` -> `需要补强`, `foundational` -> `夯实基础`), zero box-in-box clutter.
- **Figma Blueprint**: `https://www.figma.com/design/B1nBaCR0NMWwuUGkvVLQky` (`390px` Mobile + `1440px` Desktop, Light & Dark).
- **Entry & Persistence**:
  - Immediate display inside `VoiceCallPod` upon completion (`status === "COMPLETED"`).
  - Persistent history rows in `ExamWorkspace` (both Mobile and Desktop recent lists) for completed `voice_mock` sessions, linking to `/exam/:attemptId/report`.
  - `ExamReport` renders `VoiceBattleReportView` when `attempt.kind === "voice_mock"`.
  - Sticky/clear primary CTA `"让我的 Agent 针对短板一对一辅导 →"` routes to `/chat?report=<exam_id>&prompt=...` (closing the modal seamlessly).
  - Degraded/No-LLM fallback state shows honest unscored notice, model setup link (`/settings?tab=models`), and `"重新生成深度报告"` button.
  - Read-only Demo workspace remains read-only with zero mutating calls.
