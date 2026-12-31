# Permanent `/pack` Customization Skill & Sparse Pack Overlay System (Slice B)

- **Date**: 2026-12-31
- **Status**: Approved & Implementing (Scheme 2 + Decision 2A)
- **Related ADRs**: ADR 0015, ADR 0020, ADR 0024 (amended)

## 1. Objective & Architecture (Scheme 2: Immutable Base + Sparse Overlay)

Allow every authenticated user to customize their bound official Domain Pack (`ai-engineering` or `management-consulting`) via natural-language `/pack` conversations or Settings JSON import/export/reset, while preserving:
- **Zero Fork Drift**: Official `packs/<pack_id>/*` remains immutable and read-only. Workspace customizations live strictly as a sparse Strategic Merge Patch at `AuthoredDocument` path `packs/<base_pack_id>/overlay.json` (plus reusable custom skills in `skills/*.md`).
- **Single Source of Truth**: Consolidate all runtime Pack consumers (`turn_loader`, `assembler`, `tool_fit`, `audio`, `voice/mock_workflow`, `grill_engine`, `exams/validator`, `mastery_rubric`, `twin_dashboard`, `settings_workspaces`, `coach_contract`, `packs` API) onto `resolve_effective_loaded_pack()` / `resolve_effective_pack_contract()`.
- **Orthogonal Permanent Skills**:
  - `/learn`: Personal explanation preferences (`agent.md`) & episodic/fact memories (`MemoryItem`).
  - `/writing-skills`: TDD + CSO authoring craft for individual `skills/*.md`.
  - `/pack` (**new core skill**): Domain skeleton & training rules (`packs/<pack_id>/overlay.json` + pack-scoped workflows/rubrics/habits/hotwords/templates).

## 2. Three-Tier Mutability & Fail-Closed Guardrails

| Tier | Scope | Policy |
|---|---|---|
| **L0 · Immutable Ceiling** | `id`, executable extensions, raw secrets, non-Tier-A tools, enabling any tool outside base `allowed_tools`, enabling restricted `ui_capabilities` (`code_ide`, `repo_scan`, `docker_sandbox`, `sandbox`, `case_exhibit`, `pptx_redaction`) when `False` on base pack, cross-pack overlays violating ADR 0024 1-account-1-career lock | **Fail-closed reject** with structured `expected_schema` + `suggestions` for Agent self-correction. |
| **L1 · Guardrailed** | `tools_disable` (monotonic subset), `workflows_disable` (subset), `ui_capabilities_patch` (disable or safe toggles only), `competencies_patch` (`weights`, `target_levels`, `upsert`, `archive` — no hard delete of existing base keys), `rubrics_patch`, `mastery_rubric_patch` | Validated; **Decision 2A**: relaxing `pass_score < 60`, lowering `pass_score` by `>= 20`, raising `missing_dimension_score_cap >= 75`, or removing base `fail_closed_rules` automatically flags `custom_relaxed_rubric = true` with explicit `relaxed_rubric_reasons` surfaced in reports, mastery gates, T2 Diff cards, and Settings. |
| **L2 · Free Overlay** | `system_prompt_append_zh/en`, `tracks_patch`, `grill_trees_patch`, `voice_mock_blueprint_patch`, `delivery_habits_patch`, `asr_hotwords_patch`, `project_dimensions_override`, `starter_bank_additions`/`starter_bank_disable`, `curriculum_templates` | Full sparse upsert/add/remove + secret scanning + T2 Diff approval + Undo + Reset + JSON Export/Import. |

## 3. KV-Cache Safe Mid-Session Reload

- On Turn 1 of a `StudySession`, pin `pinned_pack_system_prompt` and `pinned_pack_overlay_sha` into `StudySession.context` alongside `authored_agent_md`.
- If a user approves a `/pack` change mid-session (`live_overlay_sha != pinned_pack_overlay_sha`), **never mutate `messages[0]` prefix**. Instead, emit a compact dynamic tail directive inside `turn_directives["recent_authored_updates"]` so the current session honors the new style/rules immediately with 100% KV-Cache prefix stability; fresh sessions merge the overlay directly into `messages[0]`.
- Non-prefix consumers (ASR hotwords, Voice Mock, Grill, Exams, Mastery Rubric, Twin Dashboard) consume the updated overlay immediately via `_WS_PACK_OVERLAY_PATCHES` cache.

## 4. Product Boundary Preservation

- `PRODUCT_CAPABILITIES["workspace_pack_overlay"]` is `"active_new"`.
- `PRODUCT_CAPABILITIES["custom_pack_creation"]` (creating brand-new third-party pack IDs via `kind="pack"` or writing `packs/*` via `profile_doc`) remains `"frozen"`, preserving all ADR 0020/0024 boundaries.
