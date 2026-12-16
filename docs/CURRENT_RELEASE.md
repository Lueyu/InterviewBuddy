# InterviewBuddy 开发基线

2026-12-17 核对 [dev 提交 d79d813](https://github.com/Lueyu/InterviewBuddy/commit/d79d813515a6145ac8b911ed1d62aceeaa260686)。本页以开发分支的已集成代码为准，实际部署版本、迁移与供应商可用性由部署回执确认。

| 已集成变更 | 核对入口 | 验收边界 |
|---|---|---|
| [W1 学习与测评](https://github.com/Lueyu/InterviewBuddy/pull/301) | [口述回合](adr/0021-voice-practice-turns.md)、[复盘证据](adr/0022-accepted-grounded-debrief-generation.md) | 核对原答、评分状态和引用。语音、复盘和分身生成各自依赖实际能力。 |
| [W2 可靠性与设备](https://github.com/Lueyu/InterviewBuddy/pull/302) | [连接、撤权和执行回执](adr/0019-device-execution-and-transport.md)、[版本化迁移](../server/migrate.py) | 交互读取依赖在线设备，延迟任务按租约处理。回执不全时保留未知。 |
| [W3 界面与路由](https://github.com/Lueyu/InterviewBuddy/pull/307) | [应用路由](../web/src/interview/InterviewWorkspace.tsx)、[模型设置](../web/src/interview/settings/ModelsRegistryPanel.tsx) | 登录后可使用伴学、测评、备战档案、题库与资料、设置与设备。公开文档与示例单独分流。 |
| [W4 评测与复核](https://github.com/Lueyu/InterviewBuddy/pull/308) | [评分复核](benchmarks/w4-judge-recheck-20261214.json)、[风险探针](benchmarks/w4-risk-probes-20261214.json)、[容器和 CLI](benchmarks/w4-r02-r08-container-cli-probe-20261214.json) | 每项证据只适用于记录的样本、模型和条件。查阅失败和未验证项后再引用结果。 |
| [移动与桌面体验](https://github.com/Lueyu/InterviewBuddy/pull/315)、[桌面密度](https://github.com/Lueyu/InterviewBuddy/pull/317) | [视口与移动样式](../web/src/interview/mobile/mobile-native.css)、[桌面外壳](../web/src/interview/InterviewShell.tsx) | 沿用宣纸与松烟两套主题。浏览器全屏需要用户操作，设备不支持时提供主屏幕指引。 |
| [设备、播客与报告](https://github.com/Lueyu/InterviewBuddy/pull/321) | [设备心跳](../server/app/domains/devices/pairing.py)、[播客任务](../server/app/domains/podcast/jobs.py) | 单独的设备心跳无法证明 WSS 在线。付费结果未知时保留失败状态，离线模板不能进入付费合成。 |
| [评分和历史数据](https://github.com/Lueyu/InterviewBuddy/pull/322) | [本地密钥评分](../server/app/domains/assessment/local_runner.py)、[报告与重评](../server/app/api/v1/exams.py) | 浏览器凭据仅用于当前任务。兼容旧反馈格式，重新评分需区分未配置、处理中和真实判分结果。 |
| [会话上下文 #323](https://github.com/Lueyu/InterviewBuddy/pull/323) | [会话检查点](../server/app/ai/memory/short_term/checkpoints.py)、[回合收尾](../server/app/domains/study/chat/post_turn.py) | 上游已合并。缓存效果依赖模型、对话和计量口径，旧实验的命中率不可作为新版本承诺。 |
| [客户端恢复与布局](https://github.com/Lueyu/InterviewBuddy/pull/325) | [组卷请求](../web/src/interview/exam/examRequest.ts)、[模型选择](../web/src/interview/chat/ModelPickerButton.tsx) | 组卷重试复用请求标识。历史模型已移除时可手选替代。HTTP 兼容仅解决浏览器能力差异，远程实例仍应使用 HTTPS。 |

实时出卷的[代码题示例与结构要求](../server/app/domains/assessment/exams/schemas.py)把题干示例和编辑器骨架分开。新生成的代码题缺少骨架会进入已有的修复流程。历史题目可以没有骨架，已存试卷按原快照显示。

本地和托管 CI 都要验证服务端、前端、端侧包与架构门禁。托管任务通过[隔离数据库脚本](../.github/workflows/scripts/postgres16.sh)启动 PostgreSQL 16 并核验扩展。API 重启时检查工作进程的续租和实际调用次数，工作进程退出时另测任务接管。

## B10

- [2026-12-15 精简凭证](benchmarks/routing-b10-live-20261215.json)保存 `explicit_flash` 决策和合计值。按 108 条盲测逐题复算，准确率 105/108，Macro-F1 为 0.9677，错误为 B31、B95、B98。71 条由 Flash 决策，记录了 73 次网络请求。复测 71 条均命中进程内路由缓存，P95 为 0.19 ms。这项重复查询不衡量供应商前缀缓存。
- [历史三组对比](benchmarks/routing-b10-live-20261207.json)记录当时的规则、ONNX 和 Flash 结果，Flash 答对 102/108。该次成本与其他两组成绩仅适用于历史版本。[已归档汇总](benchmarks/latest-summary.md)按生成日期查阅。
- 在仓库根目录使用项目的 Python 环境运行以下命令。命令会重新检查规约、盲测哈希和决策，并将 JSON 与 Markdown 输出到本地。它复用已保存的模型结果，无需付费调用。重新请求模型属于独立验收，须另行确认预算和输出位置。

```powershell
$run = Join-Path '.agent-runs' ('public-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
python server/scripts/run_public_benchmarks.py --output "$run/results.json" --markdown "$run/summary.md"
if ($LASTEXITCODE -ne 0) { throw '公开基准检查未通过' }
```

[Auto 离线评测](../server/acceptance/auto_quality.md)独立核对学习模式选择。CI 分别运行主集和确认集，冻结版本、规则与数据文件。请分开引用两个评测的成绩。

## 使用与发布

- 新建主线限 AI 工程。历史行业资料继续可读。自动记忆整理、Tier-C 动态执行、扩展新配对与 MCP 写入受[产品边界](adr/0020-ai-engineering-product-boundary.md)限制。
- 部署拓扑由[运行配置](../server/app/platform/runtime/profile.py)决定。云端禁止直接取仓库源码。自托管的本地推理与云端模型能力要分开验收。
- [调用账本](../server/app/ai/llm/billing/ledger.py) 当前记录 Token，金额日熔断关闭。缺少有效用量不能推断调用免费。
- 阅读[架构导览](../ARCHITECTURE.md)和[已知问题](../KNOWN_ISSUES.md)。按[本地验收流程](agent/workflow.md)使用隔离库。发布时核对[同仓 dev 到 master 流程](agent/release.md)，代码合并与生产部署分开记录。
