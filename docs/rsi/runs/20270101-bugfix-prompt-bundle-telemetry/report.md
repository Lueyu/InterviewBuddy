# RSI 优化报告 · 20270101-bugfix-prompt-bundle-telemetry（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 可观测性缺陷修复）
- **错误指纹**：`prompt-registry-unregistered-calls`
- **分支 / Worktree**：`rsi/20270101-bugfix-prompt-bundle-telemetry` / `D:\agent-interview\.agent-runs\worktrees\rsi-item4-prompt-bundle-tags`
- **核心改动（11 个生产文件，`+17/-2` 行，零 Prompt 正文 / 工具 Schema / 冻结 Manifest / KV-Cache 字节变动）**：
  1. `server/app/domains/study/curriculum/author_cloud_runner.py`（548 行，`<= 550`）：`_make_adapter_llm_caller` 新增 `prompt_bundle: str = "curriculum_author.markdown"` 并透传给 `adapter.complete(...)`；`execute_cloud_concept_task` 按 `content_format == "html_explorable"` 传入 `"curriculum_author.html"` 或 `"curriculum_author.markdown"`。
  2. `server/app/ai/harness/subagents/runtime.py`（339 行）：`build_subagent_llm_caller` 传入 `prompt_bundle=f"subagent:{(subagent_name or 'unknown').strip()[:60] or 'unknown'}"`（限长 `<= 69` 字符，防止超出 `AgentMetric.prompt_bundle_version` 的 `String(80)` 列宽）。
  3. `server/app/domains/study/mcp_coach.py`（357 行）：工具循环调用点传入 `prompt_bundle="mcp.ask_coach"`，收口调用点传入 `prompt_bundle="mcp.ask_coach.final"`（与既有 `span_name` 对齐）。
  4. `server/app/domains/ingest/screenshot_extract.py`（380 行）：`_call_vision_llm_on_image` 传入 `prompt_bundle="ingest.screenshot_extract"`。
  5. `server/app/domains/project/ephemeral_scanner.py`（504 行）：`enrich_dossier_with_llm` 传入 `prompt_bundle="project.ephemeral_deep_synthesis"`。
  6. `server/app/domains/project/source_text.py`（414 行）：`enrich_multi_projects_with_llm` 传入 `prompt_bundle="project.multi_source_synthesis"`。
  7. `server/app/ai/rag/knowledge_indexer/vlm_extract.py`（333 行）：`_transcribe_single_image` 传入 `prompt_bundle="kb.vlm_extract"`。
  8. `server/app/domains/study/import_extract.py`（529 行，`<= 550`）：`extract_questions_via_vision` 传入 `prompt_bundle="study.import_extract.vision"`，`extract_questions_from_text` 传入 `prompt_bundle="study.import_extract.text"`。
  9. `server/app/api/v1/settings_llm.py`（472 行）、`server/app/api/v1/settings_local_byok.py`（232 行）、`server/app/api/v1/settings_workspace_llm.py`（320 行）：3 处连接探活调用（`"你是连接测试助手。"`）统一标注 `prompt_bundle="settings.llm_probe"`。
- **新增回归测试**：`server/tests/test_rsi_prompt_bundle_telemetry.py`（313 行，7 个无 DB 确定性测试，使用 recording fake `AgentAdapter` 与 AST 核查覆盖全部 11 处改动点 + 3 处已自动识别守卫）。
- **未改动**：冻结清单 `docs/benchmarks/prompt-registry-manifest-20261201.json`、所有 system/user prompt 正文与工具 Schema。

## 二、具体优化思路是什么
- **监控问题与归因盲区**：近 7 天 `summary.agent.by_prompt_version` 中 `unregistered` 桶包含 `33` 次调用，是全站最差桶（`ok_rate=84.8%`、平均 `39.2s`、P95 `222.5s`、TTFT P95 `209.7s`、缓存命中率 `7.58%`）。多种异质链路混在同一桶中，无法精准拆解慢尾与失败来源。
- **逐点核实结果（复用 `PROMPT_REGISTRY.resolve_call_fingerprint`）**：
  - **已补标（原返回 `"unregistered"`）**：上述 8 个业务文件（10 处调用）+ 3 个连接探活文件（3 处调用）。`registry.py:189-194` 已支持显式 `prompt_bundle` 优先透传，未注册名直接作为 `bundle_version` 落库，无需改动冻结 manifest 或请求体字节。
  - **原本已自动识别（保持未改，避免无效 diff）**：
    - `server/app/api/v1/exams_reports.py:282,313`（`DEEP_DIAG_SYSTEM` / `DEEP_DIAG_FIX` 的 raw/zh-CN/en 均命中 `exam.deep_diagnosis` / `exam-deep-diag-v1`）。
    - `server/app/domains/study/seven_step_teaching.py:221,318`（`TEACH_SYSTEM` / `HELP_SYSTEM` 的 zh-CN/en 均命中 `teaching.coach` / `teaching-prompts-v2`）。
    - `server/app/domains/study/note_compiler/llm_runner.py:140`（24 组 `(profile, mode, lang)` 及保留首条 system 的续写调用均命中 `study_notes.summarize` / `study-notes-prompts-v5`）。
  - **刻意跳过（防止覆盖合法归因）**：
    - `server/app/api/v1/checkpoints.py:224`：`explicit_bundle` 优先级高于 SHA-256 指纹匹配，而断点续跑会重放原 `messages`/`tools`（可能属于 `study_chat.system` 或 `study_chat.agent_tools`）；无条件传静态 `checkpoint.resume` 会遮蔽原有已注册版本。
- **排查顺带发现的独立隐患（严格未混改，建议父会话另开分支处理）**：
  1. **【P1 真实运行时 Bug】`server/app/domains/study/mcp_coach.py:150,174`**：`AgentAdapter.complete` 返回的 `tool_calls` 为 `tuple[ToolCallItem, ...]`（见 `client.py:494` / `transport.py:280`），但 `mcp_coach.py` 按 `dict` 调用 `tc.get("id")`，任意真实工具调用都会抛出 `AttributeError` 并被第 302 行宽泛异常静默吞掉退化为确定性摘要（现有 `test_mcp_policy.py:384` 用了 dict mock 掩盖了该问题）。
  2. **【慢尾根因线索】`server/app/domains/study/curriculum/author_cloud_runner.py:78-150,381`**：已接入 `TurnFuse` + `stream=True` + `first_content_timeout`，但默认未关闭 `thinking_mode`（仅在截断/推理耗尽失败后重试时置 `direct_latched=True`）；且 `stream.py:366,408-420` 中每个 reasoning delta 都会重置 `_last_activity_ms`，在默认 `wall_timeout=600s` 下可持续思考至 `200s+` 无正文输出，高度吻合 `222.5s` P95 / `209.7s` TTFT P95。
  3. **【非流式子代理超时风险】`server/app/ai/harness/subagents/runtime.py:256-268`**：`wall_deadline_getter()` 为空时硬编码回退 `180.0s`，且调用 `adapter.complete(...)` 未启用 `stream=True`、`total_timeout` 或 `stream_idle_timeout`，慢思考时可能整段阻塞至 `rem`。另 `note_compiler/llm_runner.py:18-23,135-151` 仍保留 `PROFILE_OUTPUT_FUSES` 硬编码上限及 `asyncio.wait_for` 叠层超时而非 `TurnFuse`。

## 三、为什么觉得有效
1. **Red → Green 确定性实证（`bugfix-gate` 回执：`verdict: "KEEP"`，`auto_merge_eligible: true`）**：
   - **Red（改前）**：`server/tests/test_rsi_prompt_bundle_telemetry.py` `exit_code=1`（`6 failed, 1 passed`，6 个待补标/接线断言全红，已自动识别守卫绿）。
   - **Green（改后）**：`server/tests/test_rsi_prompt_bundle_telemetry.py` `7/7 passed`（`exit_code=0`）。
   - **回归 suite**：`test_prompt_registry.py` + `test_architecture_boundaries.py` + `test_screenshot_merge.py` + `test_slice2b_agentic_doc_and_vlm.py` **`29/29 passed`**（总计 `36 passed in 29.18s`，含冻结 manifest 零漂移校验与四层架构 / `<= 550` 行门禁）。
   - **静态检查**：CI 同款阻塞 `ruff check`（全部 12 个改/增文件）与默认全规则 `ruff check`（新增测试文件）均为 `All checks passed!`（`0` 错误）；未顺手修复 3 个既有文件的历史 `I001` 导入排序告警以保持最小 diff。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20270101-prompt-bundle-tags.json`。
2. **线上验证预期与边界**：
   - 本 PR 仅改变观测归因标签，不改动 LLM 请求字节或超时策略；合入部署后，新产生的 `curriculum_author.*`、`subagent:*`、`mcp.ask_coach*`、`ingest.screenshot_extract`、`kb.vlm_extract`、`project.*_synthesis`、`study.import_extract.*` 与 `settings.llm_probe` 调用将从 `unregistered` 桶拆出，可在下次 `rsi_cli.py pull` 中直接定位 `222.5s` P95 慢尾与 `84.8%` 成功率的真实责任模块。
3. **回滚条件**：
   - 纯遥测字符串参数变更，零迁移、零配置改动；如出现任何非预期回归，可执行 `git revert <merge_sha>` 单条命令回滚。
