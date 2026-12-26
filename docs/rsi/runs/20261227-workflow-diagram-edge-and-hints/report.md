# RSI 优化报告 · 20261227-workflow-diagram-edge-and-hints（workflow · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（视觉工具 `render_visual:diagram` 边契约与 Pydantic 校验提示加固）
- **分支 / PR**：`rsi/20261227-workflow-diagram-edge-and-hints`（待建 PR 合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/teaching_tools/schemas_a.py`：`DiagramArgs._validate_structure` 兼容 2 元组无标签边 `[from_idx, to_idx]`、空字符串 `[from_idx, to_idx, ""]` 与 `None` 标签 `[from_idx, to_idx, None]`（统一规范化为 `[a, b, ""]`），仍严格校验整型节点索引（排除 `bool`/浮点/越界）与标签上限（`<=100`）。
  - `server/app/ai/harness/tools/generic/visual_tool.py`：新增 `_SAFE_VALIDATOR_REASONS` 静态白名单，`_spec_issue` 在遇到 `@model_validator`/`@field_validator` 的 `value_error` 时输出明确可操作的静态错误原因（绝不回显模型输入或敏感文本），取代原先不透明的 `"spec value_error"`。
  - `web/src/interview/teaching/diagramLayout.ts`：`layoutSequence` 对空边标签做去尾部空格兜底（仅渲染序号），同时 dagre 边宽/高判空与 `cleanLabel` 保持一致。
  - `web/src/interview/teaching/TeachingRenderers.tsx`：`DiagramView` 节点详情栏在边标签为空时省略空括号 `()`，避免首屏展示 `A → B ()`。
  - `server/tests/test_diagram_edge_and_hints_regression.py`：新增 13 项后端单测，复现 `TR-FDC59D73` 真实载荷、验证全量负向边界（越界/负值/布尔/浮点/非字符串/超长/非法元组）、未入白名单敏感信息零回显及 AST 白名单同步守卫。
  - `web/tests/diagram-unlabeled-edges.test.mjs`：新增 2 项前端单测，验证 `DiagramView` 详情栏无 `()`、`DiagramCanvas` 空标签不渲染 `.cp-tb-pill-badge` 与 `sequence` 布局无尾随 `. `。

## 二、具体优化思路是什么
- **触发问题与定位证据**：生产 ECS 2026-12-24 Trace `TR-FDC59D73`（`session:450:msg:2830`，`fp=tool:cb5d1c6efa362411`）显示 `qwen4-max` 调用 `render_visual:diagram` 连续 2 轮（Round 2 & 3）触发 `INVALID_VISUAL_SCHEMA`（`render_visual:diagram` 一次通过率跌至 50.0%，`qwen4-max` 仅 33.3%）。
- **根因拆解**：
  1. 模型实际传参 `edges: [[0, 3, "倒排索引"], ..., [1, 2], ...]` 包含自然无标签连接 `[1, 2]`，前端 `DiagramCanvas.tsx` 本就支持空标签渲染，但后端 `DiagramArgs` 硬性要求 `len(edge) == 3` 且标签非空。
  2. `_spec_issue` 为防回显模型输入而完全丢弃了 `value_error` 文本，仅回传 `"spec value_error"`，导致 `qwen4-max` 在第 3 轮完全不知道哪里出错而重复发送同一非法载荷。
- **方案取舍**：采用静态白名单 `_SAFE_VALIDATOR_REASONS` 而非放开任意 `error["msg"]`，兼顾“零输入/密钥回显泄露”与“模型单次自愈”。

## 三、为什么觉得有效
1. **因果机理**：一方面直接接纳合法的 2 元组无标签边消除高频误拒，另一方面对真正的结构违规给出精准静态修复指引，切断盲目重试循环。
2. **确定性红绿门禁实证（`bugfix-gate`）**：
   - 补丁前 Red：`python -m pytest server/tests/test_diagram_edge_and_hints_regression.py -q` → `exit_code=1`（2/2 failed，复现原版 `spec value_error`）。
   - 补丁后 Green：后端 `test_diagram_edge_and_hints_regression.py` 13/13 passed；后端回归 `test_render_visual_schema_recovery.py` + `test_architecture_boundaries.py` 20/20 passed；前端 `diagram-unlabeled-edges.test.mjs` 2/2 passed、`npm run typecheck` + `npm test` exit 0；`ruff check` exit 0；`bugfix-gate` 裁定 `verdict=KEEP`。
3. **上线观测与回滚**：
   - 上线后关注 `/dev/telemetry` 工具可靠性面板中 `render_visual:diagram` 的 `first_pass_rate` 与 `fp=tool:cb5d1c6efa362411` 归零情况；如需回退可单 PR `git revert`。
