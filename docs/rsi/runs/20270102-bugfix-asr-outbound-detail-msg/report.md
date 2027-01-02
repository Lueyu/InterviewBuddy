# RSI 优化报告 · 20270102-bugfix-asr-outbound-detail-msg（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`asr-outbound-detail-dict-repr`（Item 4 审计发现，违反全局「严禁把原始 dict `str()` 直接吐给 UI」红线）
- **分支 / 基线**：`rsi/20270102-bugfix-asr-outbound-detail-msg`（基于 `origin/dev@2af76bb7`）
- **改动文件与 Diff 要点**：
  - `server/app/platform/asr.py`（530 → 538 行，`<= 550`）：
    1. 新增 `_outbound_detail(exc: OutboundPolicyError, fallback: str = "ASR 地址被出站安全策略拒绝。") -> str`：当 `exc.detail` 为 `dict` 时提取 `message` 字段并 strip，缺失或为空时回退中文默认文案（杜绝无 `message` 字典退化为 `str(dict)`）；非 `dict` 时做 strip 或回退中文文案。
    2. 将 4 处 `except OutboundPolicyError`（`transcribe_audio_bytes` 预校验/请求期 2 处，`test_asr_connection` 预校验/探测期 2 处）统一改为调用 `_outbound_detail(exc, ...)`（保留各自原有中文兜底文案），不再执行 `str(exc.detail or ...)`。
    3. 顺手修复 `ruff` I001 既有导入顺序（`import re` / `import time` 前移），确保改过文件 `ruff check` 零报错。
  - `server/tests/test_rsi_asr_outbound_detail.py`（新增 9 条 Red→Green 用例）：
    1. 覆盖全部 4 处 `OutboundPolicyError` 拦截点（`transcribe_audio_bytes` 预校验与 `model_client.post`、`test_asr_connection` 预校验与 `model_client.get`），断言 `code == "ASR_OUTBOUND_BLOCKED"`、`status_code == 422`、`message == SAFE_MESSAGE` 且不含 `{` / `}` / `'code':` / `"code":`；
    2. 参数化覆盖 5 类边界输入（缺 `message` 的字典、带空白 `message` 的字典、纯文本、空串、`None`）。
- **严守单变量边界**：未改动 `tts.py` / `outbound.py` / `blind/cases.jsonl` / 其他模块，生产代码改动严格收敛在 `server/app/platform/asr.py`。
- **顺带发现（未改动，留后续追踪）**：
  1. `server/app/ai/rag/providers/remote_http.py:36,272,291,422`：`f"... endpoint blocked by outbound policy: {exc.detail}"` 将 `OutboundPolicyError.detail` 字典直接拼接到 `RemoteRagUnavailableError`（`rag/settings_store.py:376` 面向用户已映射中文文案，但内部异常/日志仍含原始 dict repr）；
  2. `server/app/api/v1/study_chat_import_worker.py:293,296`：`str(exc.detail or "...")` 捕获 `VisionModelRequiredError` / `HTTPException`，若 `detail` 为字典会泄露原始 dict repr；
  3. `server/app/platform/tts.py:279`：`_outbound_detail` 在 `isinstance(detail, dict)` 但缺少 `message` 时会退回 `str(detail or ...)`（当前 `OutboundPolicyError` 恒带 `message`，风险低；后续可抽取到 `outbound.py` 共用）。

## 二、具体优化思路是什么
- **触发问题与定位证据**：`server/app/platform/security/outbound.py:44` 中 `OutboundPolicyError` 构造 `super().__init__(422, {"code": self.code, "message": SAFE_MESSAGE})`。而 `asr.py` 4 处捕获均使用 `str(exc.detail or "...")`，直接将 Python 字典字符串 `{'code': 'MODEL_OUTBOUND_POLICY', 'message': '模型连接被出站安全策略拒绝，请检查接口地址及部署配置。'}` 作为 `AsrError.message` 透传至 `/api/v1/audio/transcribe`、`/api/v1/settings/asr/test` 等用户错误横幅。
- **方案取舍**：
  - 对比抽出公共 helper 到 `outbound.py` 并同步改 `tts.py` vs 仅在 `asr.py` 内镜像 `_outbound_detail`：前者触碰安全底座与无关模块 `tts.py`，扩大单次 bugfix PR 爆炸半径；后者仅 +8 行（538/550 行），并补齐 `tts.py` 缺失的「无 `message` 字典」防线。
  - 其他既有调用方如 `devices_ws.py:118,211`、`retest_workflow.py:267` 已做 `isinstance(exc.detail, dict)` 守卫；本次仅修 `asr.py`，其余顺带发现按单域名原则记录留待独立处理。

## 三、为什么觉得有效
1. **因果机理**：`_outbound_detail` 在 `AsrError` 构造前解包字典并校验 `message` 非空，同时堵住「常规 `OutboundPolicyError` 字典」与「异常构造无 `message` 字典」两条 dict repr 泄漏路径，保留 422 状态码、`ASR_OUTBOUND_BLOCKED` 错误码及安全脱敏语义不变。
2. **Red → Green 与门禁实证（基于 `origin/dev@2af76bb7`）**：
   - **Red（补丁前）**：`tests/test_rsi_asr_outbound_detail.py` 退出码 `1`（**6 failed / 3 passed**，共 9 条；4 处真实 `OutboundPolicyError` 拦截点及 2 条字典边界用例均复现原始 dict repr）。
   - **Green（补丁后）**：
     - 专项复现（`tests/test_rsi_asr_outbound_detail.py`）：**9 / 9 passed**（exit `0`）。
     - 本地回归 + 架构门禁（`test_architecture_boundaries.py`、`test_error_catalog_and_contract.py`、`test_voice_practice_boundary.py`、`test_podcast_voice.py`）：**52 / 52 passed**（合专项共 **61 / 61 passed**，exit `0`）。
     - 说明：`test_model_outbound_policy.py` 同跑时其余用例通过，仅 2 条涉及 `update_llm` 读取本机开发库已有 `llm` 行（密钥与测试 `secrets_key` fixture 不匹配报 `SecretStorageError`，见 `settings_llm.py:253`）；`test_cloud_asr_transcribe.py`、`test_asr_hotwords.py`、`test_wave2_tts_and_dual_host.py` 导入 `app.main` 受本机短占位 `DATABASE_URL` 密码阻断，均留由 GitHub Actions CI ephemeral PG16 全量验收。
     - `ruff check server/app/platform/asr.py server/tests/test_rsi_asr_outbound_detail.py`：`All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = exit 1 / 9`, `repro_after = exit 0 / 9`, `regression = exit 0 / 52`, `diff_files = ["server/app/platform/asr.py"]`）。
3. **风险与回滚**：仅修改 `server/app/platform/asr.py`（538 行）并新增 1 个测试文件，无 DB/迁移/前端/Schema 变更，合并后可单条 `git revert <merge_sha>` 安全回滚。
