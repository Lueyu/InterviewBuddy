# Slice A Design Spec: Management Consulting Curriculum & `/case-tutor`

- **Date**: 2026-12-31
- **Scope**: Unlock interactive Curriculum (`系统精讲 / 商业精讲`) for `management-consulting` workspaces with domain-native authoring for **industry metric cards, financial valuation modeling, and commercial framework deep-dives**, add the `/case-tutor` pack skill, enforce non-repo runner gating (`cloud_concept` + `task_pack`), and fix the Voice Mock calibration selector bug where fill-in-the-blank starter question `MC-CASE-05` (`{{blank_0}}`) could be selected as an open verbal prompt.

## 1. Non-Goals
- Do not re-introduce the removed browser NDA redaction modal.
- Do not bloat `starter_bank.json`; keep the 14-question minimal seed set and rely on prompt-driven generation and import.
- Do not alter `1-Account = 1-Career` pack binding or touch `/pack` overlay architecture (covered separately in Slice B).

## 2. Backend Changes
1. **`packs/management-consulting/skills/case-tutor.md` & `pack.json`**:
   - Register `/case-tutor` inside `packs/management-consulting/pack.json` (`pack_skills: ["case", "pei", "case-tutor"]`).
   - Five-stage mastery loop mirroring `/tech-tutor` v3 (atomic slice pre-test -> single-gap derivation -> interactive HTML review page via `curriculum_author` `concept_cloud` -> unseen business scenario post-test -> exam-gap patch & SRS), supporting 3 consulting lesson archetypes: **Industry Metric Card (行业指标卡)**, **Financial Statements & Valuation (财务三表与估值建模)**, and **Commercial Framework Anti-Template Deep-Dive (商业框架反模板精讲)**.
2. **Backend Skill Catalog (`server/app/domains/study/builtin_skills.py`)**:
   - Register `case-tutor` with `graduation-cap` icon and quick params `stage` (`full`/`gap`/`html`/`patch`) + `focus` (`metric_card`/`valuation`/`framework`).
3. **Domain-Aware Curriculum Authoring Prompts (`packages/codekit/codekit/curriculum_consulting_prompts.py`)**:
   - Provide `is_consulting_personalization(packet)` plus `CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT` and `CONSULTING_AUTHOR_SYSTEM_PROMPT` using the locked Editorial CSS shell with zero software/code terminology.
   - Hook into `curriculum_html_author.py` and `curriculum_author_engine.py` based on `personalization_packet`.
4. **Fail-Closed Non-Repo Runner Gating**:
   - `author_edge.list_available_runners(workspace_id, allow_repo_scan=True)`: when `allow_repo_scan=False`, return only `cloud_concept` and `task_pack`, clearing `managed_repos`/`authorized_roots`.
   - `api/v1/curriculum_author.py` and `author_workflow.py` pass `allow_repo_scan=pack_allows_capability(ws, "repo_scan")`.
   - `author_service.create_author_task`: fail closed (`403 PACK_CAPABILITY_DISABLED`) via `require_pack_capability(ws, "repo_scan")` if a non-`repo_scan` workspace explicitly requests `source_repo` or `runner_type in {"builtin", "cli_adapter"}`; `_wf_create` cleanly defaults unspecified `builtin` to `concept_cloud` / `cloud_concept` for non-`repo_scan` packs.
5. **Voice Mock Calibration Filter (`server/app/domains/study/voice/mock_workflow.py`)**:
   - Exclude questions whose `format` is in `{"single_choice", "multi_choice", "fill_blank", "spot_bug"}` or whose `title` contains `{{blank_` from verbal Voice Mock calibration selection.

## 3. Frontend Changes
1. **`MaterialsHub.tsx` & `Library.tsx`**: Remove `!consulting` hiding so consulting workspaces see the Curriculum tab (`商业精讲`) and Library resume strip.
2. **`MaterialsCurriculumPanel.tsx`**: Adapt demo banner and empty-state guidance for consulting (industry metric cards, valuation, framework deep-dives).
3. **`CurriculumAuthorModal.tsx`**: For `!caps.canRepoScan` workspaces, default to `html_explorable` + `cloud_concept`, hide repo selector and local/IDE runners (`builtin`, `cli_adapter`, `mcp_pull`), render consulting pipeline stage copy, and provide 3 one-click consulting preset chips (行业指标卡 / 财务三表与估值 / 商业框架精讲).
4. **`builtinSkills.ts`**: Register `case-tutor` preset icon and quick params matching backend catalog.

## 4. Verification Plan
- Backend pytest: `test_consulting_curriculum_slice_a.py`, `test_w4c_consulting_pack_and_pptx.py`, `test_tech_tutor_integration.py`, `test_architecture_boundaries.py`, OpenAPI route drift check.
- Frontend tests: `web/tests/consulting-curriculum-slice-a.test.mjs`, `web/tests/curriculum-library-and-popovers.test.mjs`, `web/tests/w4c-consulting-redaction.test.mjs`, `npm run build`.
