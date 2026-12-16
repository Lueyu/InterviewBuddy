# InterviewBuddy 开发基线

2026-12-15 核对 [dev 提交 9caa2b3](https://github.com/Lueyu/InterviewBuddy/commit/9caa2b328b466fffbb73fea335eae5e945a1b56b)。这里记录可从仓库验证的行为。生产版本、数据迁移以及供应商可用性需要各自的部署回执。

| 已集成变更 | 核对入口 | 验收边界 |
|---|---|---|
| [W1 学习与测评](https://github.com/Lueyu/InterviewBuddy/pull/301) | [口述回合](adr/0021-voice-practice-turns.md)、[复盘证据](adr/0022-accepted-grounded-debrief-generation.md) | 核对原答、评分状态和引用。语音、复盘和分身生成各自依赖实际能力。 |
| [W2 可靠性与设备](https://github.com/Lueyu/InterviewBuddy/pull/302) | [连接、撤权和执行回执](adr/0019-device-execution-and-transport.md)、[版本化迁移](../server/migrate.py) | 交互读取依赖在线设备，延迟任务按租约处理。回执不全时保留未知。 |
| [W3 界面与路由](https://github.com/Lueyu/InterviewBuddy/pull/307) | [应用路由](../web/src/interview/InterviewWorkspace.tsx)、[模型设置](../web/src/interview/settings/ModelsRegistryPanel.tsx) | 登录后可使用伴学、测评、备战档案、题库与资料、设置与设备。公开文档与示例单独分流。 |
| [W4 评测与复核](https://github.com/Lueyu/InterviewBuddy/pull/308) | [评分复核](benchmarks/w4-judge-recheck-20261214.json)、[风险探针](benchmarks/w4-risk-probes-20261214.json)、[容器和 CLI](benchmarks/w4-r02-r08-container-cli-probe-20261214.json) | 每项证据只适用于记录的样本、模型和条件。查阅失败和未验证项后再引用结果。 |

## 使用与发布

- 新建主线限 AI 工程。历史行业资料继续可读。自动记忆整理、Tier-C 动态执行、扩展新配对与 MCP 写入受[产品边界](adr/0020-ai-engineering-product-boundary.md)限制。
- 部署拓扑由[运行配置](../server/app/platform/runtime/profile.py)决定。云端禁止直接取仓库源码。自托管的本地推理与云端模型能力要分开验收。
- [调用账本](../server/app/ai/llm/billing/ledger.py) 当前记录 Token，金额日熔断关闭。缺少有效用量不能推断调用免费。
- 阅读[架构导览](../ARCHITECTURE.md)和[已知问题](../KNOWN_ISSUES.md)。按[本地验收流程](agent/workflow.md)使用隔离库。发布时核对[同仓 dev 到 master 流程](agent/release.md)，代码合并与生产部署分开记录。
