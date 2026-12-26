# ADR 0018: 存储分层、300 MB 云端配额、半精度向量、全站熔断与 `ObjectStore`

- 状态: `ACCEPTED`
- 日期: 2026-12-11
- 关联: [ADR 0013](0013-two-topologies-codekit-and-device-tasks.md)、[ADR 0003](0003-no-vendor-sdk.md)、[2026-12-10-generic-harness-and-plugin-packs-design.md](../superpowers/specs/2026-12-10-generic-harness-and-plugin-packs-design.md) §21.3–§21.6；`server/app/platform/runtime/{storage_quota.py,spend_fuse.py,profile.py}`、`server/app/platform/storage/object_store.py`、`server/migrations/20261210_halfvec_and_podcast_object_store.sql`、`packages/codekit/codekit/{cache.py,indexer.py,semantic.py}`、`packages/cli/interviewbuddy_cli/state_db.py`
- 决策者: Lueyu

## 背景

[ADR 0013](0013-two-topologies-codekit-and-device-tasks.md) 确立了 T1（云端 + 原生 CLI）与 T2（完全自托管）两套拓扑的架构边界。在 Wave 3 落地存储与成本护栏时，需要把**「数据库存什么、对象存储存什么、本地 CLI 存什么、配额超限与资金触顶如何优雅降级」**固化为可验证的数据契约与迁移方案：
1. 云端 PostgreSQL 原将播客 MP3 存为 `LargeBinary`（`BYTEA`）且向量列使用全精 `float32`（`vector(512)` / `vector(1024)`），在 2C2G 小规格实例与多用户增长下极易把昂贵的事务库磁盘打满；
2. 用户上传大型代码仓库、PDF 资料或无限堆积长对话消息时，需要硬性空间上限与可行的减容出口（而非静默 OOM/500）；
3. `packages/codekit/` 若对整个代码仓库做全量块级向量嵌入，不仅在本地拖慢扫描速度、撑爆索引体积，还会产生大量低信噪比冗余向量。

## 决定

在延续 [ADR 0013](0013-two-topologies-codekit-and-device-tasks.md) 拓扑原则的基础上，实施以下存储分层、配额与熔断实现：

1. **PostgreSQL 16 只存结构化事实源与 `halfvec` 半精度向量**：
   - 迁移 `server/migrations/20261210_halfvec_and_podcast_object_store.sql` 在 `pgvector` 0.7+ 支持 `halfvec` 时，将 `search_chunks`（512/1024 维）与 `memory_items`（512 维）向量列升级为 `halfvec`（存储与索引体积减半），并在底层缺少 `halfvec` 时安全保留原列自适应运行。
   - **禁止落库二进制大原件**：简历、PPT、PDF、录音原始文件解析提取文本/卡片后即焚或仅留用户本机；`podcast_episodes` 仅永久保留脚本、音色、语速、时长与费用等元数据。
2. **云端 300 MB/工作区配额与三条引导出口**（`server/app/platform/runtime/storage_quota.py`）：
   - `DEPLOYMENT_PROFILE=cloud` 下默认配额 `300 MB`（`self_hosted` 默认不限），按 `knowledge_documents`、`search_chunks`、`study_messages`、`memories`、`podcasts`、`projects` 六类实时核算（`/api/v1/runtime/storage-quota`）。
   - 超限返回 HTTP **`413 STORAGE_QUOTA_EXCEEDED`** 及结构化减容指引：`delete_large_documents`（删大资料）、`convert_to_local_collection`（连设备改用 `LocalLibraryIndex` 原地索引）、`archive_excess_sessions`（`POST /api/v1/runtime/storage-quota/archive-sessions` 清理旧会话原始消息，自动保留会话摘要与全部长期记忆）。
3. **30 天 TTL `ObjectStore` 与分段流式重生成**（`server/app/platform/storage/object_store.py`）：
   - 播客 MP3 迁出 PG 至抽象接口 `ObjectStore`：T1 云端使用纯 `httpx` + OSS HMAC-SHA1 签名的 `OssObjectStore`（遵守 [ADR 0003](0003-no-vendor-sdk.md)，不引入 `oss2` 重型 SDK）；T2 自托管使用带 `.meta.json` 过期边车的 `LocalDiskObjectStore`。
   - 音频统一 **30 天 TTL**（`DEFAULT_PODCAST_TTL_DAYS = 30`）；过期后读取返回 `410 PODCAST_AUDIO_EXPIRED`，触发基于永久保留脚本的分段并发流式重生成（首段完成即开始播放）。
4. **全站日消费熔断（`spend_fuse.py`）与 Plan B 限额**：
   - 云端默认 **¥40/日**（UTC+8 统计 `private_model_calls` 非评测调用，可由环境或 `AppSetting("spend_fuse")` 覆盖），触顶后自动触发优雅降级：RAG 切回纯 PG `bm25_only`、阻断远端 TTS（前端自动降级至 `window.speechSynthesis`）、阻断 `web_search` 与 Plan B 代码片段云端中转（云端原本亦限 **1 仓库/日/人**）。
5. **CLI 本地 `<IB_HOME>` 与 `codekit` 三层存储上限**：
   - 本地设备状态保存在 `device.sqlite`（WAL 模式）、`config.toml`（严禁存密钥）与 `device.yaml`；密钥入系统钥匙串（不可用时退回 `0600` `.credentials`）。
   - `codekit` 构建**三层代码知识**：① `repos/` 固定 commit 浅克隆源码；② `index/<repo>@<sha>.sqlite` 结构索引（符号/引用/import + FTS5 BM25）；③ `ArtifactSemanticIndex` **仅对分析产物（模块摘要、关键链路、讲述稿、追问答案）做向量化，不对源码全量切块向量化**（5 GB LRU 淘汰，删项目同步清源码与索引）。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 继续使用全精 `float32` 向量 + 永久保留 MP3 `BYTEA` | 磁盘与内存索引翻倍，2C2G 云端单机快速触达磁盘瓶颈且备份包体积失控 |
| 云端配额超限后直接 500 或静默删除老数据 | 用户丢失重要记忆或无法理解报错原因；结构化 `413` 引导 + 保留摘要和记忆的归档策略可安全减容 |
| 对本地代码仓库全部源码切片做向量化 | 产生上万高噪音冗余向量，拖慢本地建库且在 `sqlite-vec` 不可用时检索变慢；结构索引 + 产物向量更精准轻量 |

## 后果

**收益**：
- **硬性可预测的云端成本曲线**：`halfvec` 减半向量开销 + `ObjectStore` 30 天 TTL 清除沉睡音频 + `300 MB` 工作区配额 + `¥40/日` 熔断形成四重硬件/资金保护网；
- **云端轻量化打包**：将重型本地 ONNX 运行时与离线语音拆入 `server/requirements-local-extras.txt`，云端镜像基于 `server/requirements-cloud.txt` 保持轻量启动；
- **零备份负担的本地缓存**：`<IB_HOME>` 下源码与索引全部标记为可再生衍生品（与 [ADR 0013](0013-two-topologies-codekit-and-device-tasks.md) 互为补充），用户无须备份本地缓存目录。

**代价与已知短板**：
- 当底层 PostgreSQL 实例未安装 `pgvector 0.7+`（缺少 `halfvec` 类型）时，迁移会跳过 `ALTER COLUMN` 保持 `vector` 列，导致该实例无法立即享受向量体积减半收益；
- 本地 `codekit` 不对原始源码行做全文向量化，若某次提问完全脱离符号名/文件路径且未落入任何分析产物描述，需依赖结构检索与 `code_search_text` / `rg` 关键词补充；
- 30 天未收听的播客音频自动清理后，用户再次收听需重新调用 TTS 合成（受网络与日熔断状态制约）。

## 表述口径

> 在 [ADR 0013](0013-two-topologies-codekit-and-device-tasks.md) 的两套拓扑边界下，我们把存储拆成三条线：**PG 16 只存结构化事实与 `halfvec` 向量（云端 300 MB 配额）**、**30 天 TTL `ObjectStore` 存音频等可再生重介质（云端纯 `httpx` HMAC-SHA1 对接 OSS，零重型 SDK）**、**本地 `codekit` 用 5 GB LRU 缓存保存浅克隆源码、FTS5 结构索引与仅限分析产物的语义向量**，并用 `¥40/日` 全站消费熔断守住成本底线。

## 复核触发条件

- 若单份 `search_chunks` / `memory_items` 规模突破百万行且 `halfvec` 召回精度出现统计可见下降，须对 `rag_benchmark_v2` 重跑 `float32` vs `halfvec` 消融对比；
- 若用户对「30 天播客过期重生成」产生高频抱怨或企业版需永久音频归档，须评估分级 TTL 或按对象存储容量单独计费方案。


## 2026-12-13 D6A 收敛修订

依据 12 月 12 日批准的 D6A，原文的“四重硬性保护网”限定为以下可验证范围：

- 平台 LLM 在出站前事务预留，实际 usage 结算；无单价不得退为 token-only。平台总日限额也参与预留，账本不可读拒绝新增付费。
- 工作区 BYOK 只记真实 token 和调用状态，平台金额为零；不代表供应商免费。读取或解密失败、已有无效配置不得静默切换至平台 Key。
- ASR/TTS 仅用加密工作区凭据，平台音频尚无可靠预留/实际计价契约，暂不启用。官方 SiliconFlow ASR Key 可供同供应商 TTS 使用。TTS BYOK 不套用平台消费熔断，播客供应商真实费用记未知，禁止把字符估算当实际费用。
- 指定 OSS 后配置不完整即不可用，不回退本地磁盘。30 天元数据过期拒绝读取；物理回收仍须运维配置和验证 OSS 生命周期，代码不能证明已回收。
- 300 MB 核算是 PG 内容字节估算，排除音频对象、索引和数据库开销。只展示已有资料库删除入口；归档 API 保留，但不宣称账户页已有完整入口。
- 保留消费用户明确生成请求的播客队列；自动 Dreaming 与主动后台生成默认关闭由 D1 切片落实。未做真实供应商、生产对象存储或真机验收。

## 2026-12-26 零计费与显式熔断对齐修订（Slice 1C）

- 平台 LLM 账本（`server/app/ai/llm/billing/ledger.py`）已收敛为 `token_only` 模式（仅记真实 token 与状态，不阻塞未定单价模型），并移除空转的全局 `pg_advisory_xact_lock`（`settle` 仅保留单行主键 `FOR UPDATE`），消除多工作区/并行子代理并发串行瓶颈。
- `spend_fuse.py` 与零计费策略对齐：默认 `daily_spend_fuse_cny=None`（零计费不误触发）；当运维通过环境变量 `SPEND_FUSE_DAILY_LIMIT_CNY`、`AppSetting("spend_fuse").daily_limit_cny`、显式 `daily_limit_cny` 参数或手动急停开关 `AppSetting("spend_fuse").tripped=True` 启用熔断时，真实聚合 `private_model_calls.charged_nano_cny`（账本不可读则 fail-closed 触发熔断）并下发降级列表；BYOK 音频与工作区自有 Key 仍按 D6A 独立核算。在 `ledger.py` 维持 `token_only`（新行 `charged_nano_cny=0`）期间，运维如需立即全局熔断应设置 `AppSetting("spend_fuse").tripped=True` 或 `SPEND_FUSE_DAILY_LIMIT_CNY=0`。
