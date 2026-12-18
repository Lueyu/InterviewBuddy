# ADR 0013: 两套部署拓扑（T1 云端+CLI / T2 完全自托管）、数据存储分工、配额与设备任务邮箱

- 状态: `ACCEPTED`
- 日期: 2026-12-10
- 关联: [2026-12-10-generic-harness-and-plugin-packs-design.md](../superpowers/specs/2026-12-10-generic-harness-and-plugin-packs-design.md) §21；`server/app/platform/runtime/{profile.py,capabilities.py,spend_fuse.py,storage_quota.py}`、`server/app/platform/storage/object_store.py`
- 决策者: Lueyu

## 背景

随着 InterviewBuddy 从单一本机开发态演进到支持云端服务（T1）与开源完全自托管（T2），系统同时面临三类结构性约束：
1. **代码与大文件隐私/算力边界**：云端服务器不能克隆用户的私有仓库、不能保存原始二进制文件，也不能在多租户云主机上直接探测或运行 Docker 代码沙箱；源码检索、深扫与只读 Docker 验证必须下沉到用户设备端原生 CLI + `packages/codekit/`。
2. **云端存储与算力成本边界**：若将播客 MP3（`LargeBinary`）、全精 `float32` 向量与无上限历史消息直接堆在云端 PostgreSQL，单用户即可迅速放大存储与 API 账单；必须用 `halfvec`（空间减半）、300 MB/人云端配额、30 天 TTL 对象存储与全站日消费熔断守住成本。
3. **统一代码路径与禁止双模分叉**：业务代码禁止通过环境变量分支（废除 `APP_RUNTIME_MODE`），两套拓扑必须共享同一套服务端与前端代码。

## 决定

1. **仅支持两种部署拓扑，统一由 `DEPLOYMENT_PROFILE=cloud|self_hosted` 提供配置默认值**（严格限制在 `server/app/platform/runtime/` 读取，业务/AI/API 层禁止分支）：
   - **T1（云端 + CLI）**：默认拓扑；浏览器端强制账号体系（Demo 工作区保持只读可浏览）；结构化学习数据在云端 PG，源码与原始大文件留在设备端。
   - **T2（完全自托管）**：同一套服务端 + 网页（Docker Compose）+ 同机原生 CLI 设备 Agent；无官方云同步通道。
   - 不支持「本地完整版连官方云」的第三种混合拓扑；工具与代码能力只取决于**账号是否配对设备及其上报能力**（`RuntimeCapabilities`）。
2. **结构化数据与重原件分工**：
   - 服务器（PG）仅保存结构化事实源：账户/设置、长期记忆、ProjectCard/档案、题库、抽取后文本与 `halfvec` 向量、播客脚本与参数、不可篡改评测历史、会话摘要。
   - 云端每工作区默认 **300 MB 配额**（`self_hosted` 默认不限），超额返回 `413 STORAGE_QUOTA_EXCEEDED` 并引导删大文件、转本地资料集合或归档旧会话原始消息（保留摘要与长期记忆）。
   - `podcast_episodes.audio`（`BYTEA`）迁出至 `ObjectStore`（T1：纯 `httpx` HMAC-SHA1 阿里云 OSS；T2：本地磁盘 `.meta.json`）并设 **30 天 TTL**；过期返回 `410 PODCAST_AUDIO_EXPIRED` 并支持分段并发首段即播的 `regenerate-stream`。
3. **全站熔断与服务器零代码执行边界**：
   - 云端默认 **¥40/日**全站消费熔断（`PrivateModelCall`），触发后 RAG 自动降级为 PG `bm25_only`、拦截 TTS 与 `web_search`（工具 schema 保持会话内常量，`PolicyEngine` 返回 `deny(QUOTA_EXHAUSTED)`）；Plan B 云端代码片段中转限 **1 仓库/日/人**。
   - 服务器永不探测或执行本地 Docker：`/api/v1/sandbox/status` 固定报告 `server_exec=false, device_required=true`，未配对设备执行请求统一返回 `403 DEVICE_REQUIRED`。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 保留 `APP_RUNTIME_MODE` 双模代码分叉 + 本地完整版直连云端 | 产生两套状态机与同步冲突面，难以保证单一事实源与测试一致性 |
| 播客 MP3 继续存 PostgreSQL `BYTEA` | 占用昂贵事务型数据库存储与备份带宽，且难以实施 TTL 生命周期清理 |
| 引入官方 `oss2` Python SDK | 违反 [ADR 0003](0003-no-vendor-sdk.md) 无厂商重型 SDK 约束；纯 `httpx` HMAC-SHA1 签名可控、轻量、易测试 |
| 云端服务器运行多租户 Docker 沙箱 | 存在容器逃逸、资源耗尽与不可信代码上云的运维及安全代价 |

## 后果

**收益**：云端 PG 体积与日账单有硬性上界；T1 与 T2 共用同一代码底座，消除了环境分支漂移；用户私有仓库和原始资料留在设备本地。

**代价与已知短板**：
- 无配对在线设备的纯网页用户在 T1 云端无法运行动态代码沙箱（只能看静态评审，需连接设备解锁）；
- 30 天未播放的播客音频会过期，再次收听需触发分段流式重生成（依赖在线 TTS 可用且未触发日熔断）；
- 若数据库底层未安装支持 `halfvec` 的 pgvector 0.7+，迁移会保留现有 `vector` 列并由代码自适应降级，无法立即享受减半体积红利。

## 表述口径

> 我们把部署差异收敛成两套共享同一代码底座的拓扑默认值（`DEPLOYMENT_PROFILE` 仅在 `platform/runtime/` 读取），能力开放只看 `RuntimeCapabilities` 探测到的在线配对设备与配额状态。PG 拒绝二进制大对象（`podcast_episodes.audio` 迁出到 30 天 TTL `ObjectStore`、`halfvec` 向量减半 + 300 MB 配额 + ¥40 日熔断），服务器永不克隆私有仓库或运行不可信代码。

## 复核触发条件

- 当设备任务邮箱（W3-C）与本地只读沙箱（W3-D）全链路合入后，验证端到端 `sandbox.run` 异步回执与多设备路由；
- 若未来决定为企业私有云提供托管沙箱集群，须另立 ADR 评估强隔离（如 Firecracker/gVisor）及单独计费模型。

## 2026-12-18 修订：T1 云端双端显式授权的内存切片源码联动

- **背景**：主力使用 T1 云端 ECS 网页 + 本机 CLI 精读源码与互动辅导时，仅靠本地子代理脱敏卡片无法支持划词直接对照真实源码细节讲解。
- **修订决定**：
  1. T1 云端默认仍为 **零源码上云（Fail-Closed）**；新增工作区设置 `edge.allow_cloud_source_transfer`（T1 默认 `false`，T2 默认 `true`，Demo 永久禁用 `false`）。
  2. 仅当用户完成 **双端显式授权**——① Web 设置页开启 `edge.allow_cloud_source_transfer`；② 本机 CLI 对目标目录授予 `--scope source` 权限（`source_disclosure_allowed`）——T1 才放行有界只读源码 RPC（单次 `<= 150` 行，`read_slices` / `read_symbol_slice` / `read_skeletons` / `search_text` / `list_tree`）。
  3. **不可绕过护栏**：业务代码原文不做语义脱敏，但本机端硬保留密钥/凭据黑名单（`check_privacy_blocklist`）与目录白名单；云端仅在当轮内存上下文送入 LLM 推理，**绝不落盘云端源码快照或 PG 源码表**。
  4. 为保证 Prefix KV Cache 跨轮与切换开关期间 100% 字节恒定，`CODE_TOOL_ORDER` 在具备 `repo_scan` 能力的 Pack 下于 T1 与 T2 统一纳入会话常量工具集（未授权调用时 fail-closed 返回 `SOURCE_ANALYSIS_LOCAL_ONLY` 并指向 `/settings?tab=devices`）。
