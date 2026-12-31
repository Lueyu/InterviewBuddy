# Chat Side Question Split Pane — Design Spec

> Approved Gate 1 Figma Page: [13 · Chat Side Question · Split Pane & Sub-Thread](https://www.figma.com/design/tNtqyWj9mv9MeVCylv4Gas?node-id=832-2) (File `tNtqyWj9mv9MeVCylv4Gas`, Page `832:2`).

## 1. Goal & Non-Goals

- **Goal**: Let users highlight any excerpt in normal chat (`/chat/:sessionId`), click **「问这段」**, and open a clean right-side split-screen chat pane (**侧边追问**) to hold isolated, persisted multi-turn Q&A without polluting the main conversation context or Prefix KV-Cache.
- **Explicit Scope**:
  - **Model (Option A — Persisted Sub-Thread)**: Child `StudySession` rows linked via `parent_session_id` with Fork-on-Read parent context snapshot frozen at anchor time.
  - **Trigger (Minimalist)**: Highlight-selection floating toolbar (`SelectionAskPopover` reused from Study Split Pane, labeled **「问这段」**) only — zero extra buttons added to main message footers.
  - **Right Split UX**: Minimalist Q&A pane (anchored excerpt card + quick starter chips + lightweight read-only retrieval + send/stop composer), mutually exclusive with Study Split Pane (`study_note`) and Question Peek Pane (`question`), sharing `SplitResizeHandle` and mobile dual-tab switcher.
- **Non-Goals**: No nested side-threads inside side-threads; no Mock/Grill/Skill/Upload/Voice/Feedback bloat inside the side pane; no merging side replies back into the main thread in this slice.

## 2. Backend Architecture & Data Model

### 2.1 Database Migration (`server/migrations/20261231_chat_side_threads.sql`)

- Add nullable `parent_session_id INTEGER REFERENCES study_sessions(id) ON DELETE CASCADE` to `study_sessions`.
- Add partial composite index `ix_study_session_parent ON study_sessions (workspace_id, parent_session_id, updated_at DESC) WHERE parent_session_id IS NOT NULL`.
- Matching rollback script: `server/migrations/rollback/20261231_chat_side_threads.sql`.

### 2.2 API Contract (`server/app/api/v1/study_chat_side_threads.py`)

Mounted under `/api/v1/study/sessions`:

- `GET /{parent_session_id}/side-threads`:
  - Returns non-hidden child sessions (`parent_session_id == parent.id`, `hidden_at IS NULL`) ordered by `updated_at DESC, id DESC`.
  - Each item includes `id`, `parent_session_id`, `title`, `anchor_message_id`, `anchor_role`, `quoted_text`, `message_count`, `turn_count`, `created_at`, `updated_at`, `is_generating`, `generating_stage`.
- `POST /{parent_session_id}/side-threads`:
  - Rejects Demo read-only workspaces (`403`) and nested side threads where `parent.parent_session_id is not None` (`422`).
  - Validates optional `anchor_message_id` belongs to `parent_session_id` (`404` otherwise).
  - **Fork-on-Read Snapshot**: Reads up to 6 completed parent messages up to and including `anchor_message_id` (or latest 6 if no anchor) and freezes them into `context["side_question"]`:
    - `parent_session_id`, `anchor_message_id`, `anchor_role`, `quoted_text` (<= 1200 chars), `parent_context_snapshot` (`[{id, role, excerpt}]`).
  - Inherits read-only pointers from parent (`pinned_pack_id`, `active_model_id`, `mode`, `project_id`), sets `active_mode="free"`.
- `DELETE /{parent_session_id}/side-threads/{side_session_id}`:
  - Rejects Demo read-only workspaces (`403`); verifies parent/child link; interrupts any live `generating` reply; marks `hidden_at = now`, `status = "ended"`.
- **Existing Route Updates**:
  - `GET /study/sessions` filters `StudySession.parent_session_id.is_(None)` so side threads never appear in the left main history rail.
  - `GET /study/sessions/{id}` includes `side_thread_count` (single `COUNT(*)` for root sessions, `0` for child sessions) and `parent_session_id` in `session_item()`.
  - `DELETE /study/sessions/{id}` cascades soft-hide (`hidden_at = now`) + interrupts active generation on child side threads.
  - Sending, streaming, interrupting, and retrying inside a side thread reuse `/study/sessions/{side_id}/messages`, `/stream`, `/interrupt`, `/retry` and `TurnFuse` unchanged.

### 2.3 Context Assembly & Lightweight Toolset Isolation

- `server/app/ai/harness/context/side_question.py`:
  - `build_side_question_directive(side_ctx)`: builds `turn_directives["side_question_context"]` with `quoted_text`, `anchor_role`, `parent_context_snapshot`, and concise Q&A guidance (no workflow switching, no mutation/navigation claims).
  - `SIDE_QUESTION_TOOL_ORDER = ("query_resources", "get_resource", "search_knowledge", "render_visual")` (+ `"web_search"` when enabled).
- `server/app/ai/harness/tools/toolset.py`:
  - When `session_ctx.get("side_question")` is present, `ToolsetComposer.pin_session_toolset` pins only the constant read-only lightweight subset (SHA-256 locked for intra-thread Prefix KV-Cache; excludes `propose_*`, `run_workflow`, `ui_navigate`, `load_skill`, `update_plan`, `code_*`, `sandbox_run`).
- `server/app/domains/study/chat/turn_loader.py` & `service.py` & `study_chat_accept.py`:
  - Child sessions stay locked to `active_mode="free"`, skip `interview_workflow`, `grill_state`, `tech_tutor_state`, `nl_project_bind`, `study_mastery`, and skip global long-term memory extraction (`run_post_turn_memory_lifecycle`), persisting only prefix pins so main session & global memory stay unpolluted.

## 3. Frontend Architecture & Responsive UX

### 3.1 Reused Assets

- `SelectionAskPopover.tsx`: Extended with optional `messageId` / `messageRole` detection (`data-message-id`, `data-message-role`), `excludeSelector`, and `primaryLabel`. Fully backward-compatible with `StudyCurriculumReader.tsx`.
- `ChatWorkspaceSidePanes.tsx`, `SplitResizeHandle.tsx`, `ChatWorkspaceTopBar.tsx`, `chat.css`: Reuses `data-split-study="true"` grid, draggable ratio, and mobile dual-tab switcher (`主对话 | 侧边追问 (N)`).
- `useConversation.ts`: Supports `{ emitGlobalEffects?: boolean }` (default `true`; `false` for side threads so SSE `client_effects` / history notifications never hijack the main chat).

### 3.2 New Modules

- `web/src/interview/chat/sideQuestionApi.ts`: Types & REST helpers (`listSideThreads`, `createSideThread`, `deleteSideThread`).
- `web/src/interview/chat/useSideQuestionController.ts`: Owns URL `?side_thread=<id>` synchronization, lazy draft state (`PendingSideDraft`), thread list loading/caching, jump-to-anchor highlight trigger (`anchorFlashMessageId`), and mutual exclusion with Study / Question Peek panes.
- `web/src/interview/chat/SideQuestionPane.tsx` + `web/src/interview/chat/sideQuestionPane.css`:
  - Single `48px` desktop header (`侧边追问 · <snippet> N/M ▾` opaque dropdown + `×`), or on mobile `<= 768px` Layer 1 `44px` split tabs + Layer 2 `38px` borderless switcher strip (`>= 74%` content area).
  - Anchored Quote Card (soft `bg-subtle` + `1px` hairline border, **zero decorative left color bar**, collapsible when long, `定位原文 ↗` smoothly scrolls + 1.2s highlights anchored main message).
  - Empty Draft State (lazy creation — zero DB write until first send) with 3 quick-starter chips (`通俗解释这段`, `举个实战例子`, `面试会怎么深挖`).
  - Populated / Streaming state with `UnifiedProse`, `SmoothReplyProse`, compact retrieval activity disclosure, copy action, and minimal bottom composer (`16px` mobile input text, `36px` `r=8px` Send / Crimson Stop CTA with `::after` 44px touch target).
  - Complete 5-state coverage: Empty Draft, Single Layout-Matched Skeleton, Populated/Streaming, Degraded Recovery (`去配置模型` / `重试这条追问`), Demo Read-Only (`演示空间仅支持浏览` + `登录解锁追问`).
- `ChatSessionHeader.tsx`: Conditionally renders `追问 (N)` pill beside `精读` ONLY when `sideThreadCount > 0` or side pane is open (zero chrome cost when unused).

## 4. Verification Plan

1. **Backend pytest**: `server/tests/test_chat_side_threads.py` + `server/tests/test_architecture_boundaries.py`.
2. **Frontend build & tests**: `npm run build`, `npm run test` (including `frontend-architecture-guardrails.test.mjs`), plus unit tests for `SelectionAskPopover` & `sideQuestionApi`.
3. **Adversarial E2E + Live-LLM + Responsive QA**:
   - Real Chromium Playwright flow on `1440×900`, `360×680` (`hasTouch: true`), `390×700` (`hasTouch: true`), Light & Dark, with real LLM streaming reply (`tokens_used > 0`), reload persistence, `定位原文` scroll-highlight, multi-thread switch/delete, mutual exclusion with `精读`, and `measure-ui.cjs` computed geometry audit.
