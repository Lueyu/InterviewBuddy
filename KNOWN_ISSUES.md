# InterviewBuddy 已知短板与工业级差距清单

> **2026-12-17 复核**　以 [当前开发快照](docs/CURRENT_RELEASE.md) 与[请求导览](ARCHITECTURE.md)为准。本清单保留原问题编号、历史方案与当时的实测结果。下文的完成状态表示对应改动已经合入，开关、数据集和部署情况仍须逐项核实。早期合成结果已移入[历史档案](docs/benchmarks/archive_v1_synthetic/README.md)，不可作为真实供应商数据。原排期保留供追溯。
>
> 发生变化的条目包括 A5 端侧索引、C4 手动整理与时间衰减、D8 图片和口述、E2 仅计 Token、F5 迁移登记、G8 配置检测和 I4 入口收敛。失效的私人教程链接已移除。文中的历史行号仅用于回看原版本。
>
> 审计日期：2026-11-27（二轮）；2026-11-28（三轮）；2026-11-29（四轮终审）；**2026-12-03 五轮工业级深水区复审（对照 `origin/dev` @ `c0f3cbc` 全量源码与 `docs/benchmarks/` 回执，覆盖第 0–4 波已落地 54/73 项的真实工业成色核查）**。
> 本地可选看板由 `scripts/build_known_issues_page.py` 生成，公开仓库以此清单为准。
> 目标：**聚焦上海 AI Agent 社招 P6 / P6+（65–75w）第一梯队真工业级竞争力**（原生多轮与流式工具网关 / 多格式版面感知知识库与真神经 Hybrid RAG / 结构化语义信号驱动状态机与记忆治理 / 真模型多步轨迹与前缀缓存实测 / 跨进程可观测与 OTel GenAI Span 树）。第 0–4 波（v1 工程底座 33 项 + 排程外 16 项安全止血）已完工；**第 5–8 波（四大工业级攻坚战役，共 15 项，约 4 周单人专注工时，多轨可并行压缩至 2.5–3 周）**专门根治五轮复审暴露的「正则/词表伪智能」与「合成/自测假跑分」代差；第 9 波（24 项）作为**冻结备选池**，冲刺期坚决不碰。
>
> 严重度定义（按 **上海一线 AI Agent 岗面试杀伤力 + 生产致命度** 校准）：
> - **P0**＝Agent 核心能力硬缺口、多轮协议/检索切块/评分护栏硬伤、或必被资深面试官一针击穿的伪智能/假跑分死穴（**第 0–3 波及第 5–8 波必拿**）；
> - **P1**＝工业级 Agent 体系完整度标配或高溢价差异化筹码（第 1–8 波）；
> - **P2**＝通用 Web/SaaS 运维安全债、需要长周期用户样本的统计项或外围多媒体功能（统一进第 9 波冻结池或标 `ACCEPTED`，严禁抢占主战场工时）。
>
> 状态标记：`OPEN`（未动）/ `IN_PROGRESS`（PR 或工作树在途）/ `DONE`（已合入 `origin/dev`）/ `ACCEPTED`（明确接受取舍并备好架构话术）。
>
> **五轮工业级深水区复审核心纠偏（2026-12-03 必读）**：
> 1. **第一梯队底座经得起追问（~38 项，勿推倒）**：网关协议（`C7/B7/B8/C1`）、事务性 Outbox 与优雅排水（`F1/F4/E1–E3/F3/F6–F8/D4/D9`）、安全隔离（`H1–H4/H8/G1/G3–G6`）、HITL 与会话模式（`K2/B4`）及唯一真模型评测 `D1`/`D5` 工程扎实。
> 2. **根治 6 项「正则/泄题词表伪智能」与 5 项「合成/自测跑分及跨进程监控水分」**：原 v1 `A1/A6/B3/C5/C2/B2` 存在 `ts_rank_cd` 冒充 BM25、37 维自指 `KNOWN_ISSUES` 概念轴泄题、9 权重公式冒充 Cross-Encoder、后端黑话词频正则判深度、固定句式正则提记忆与路由 0 次调 Flash 等硬伤；原 `A4/B1+K1/C3+E4/K3/G2` 存在 69 篇小语料、`selftest 1.0000`、`synthetic_transport` 假睡 `sleep`、Worker 进程 `/metrics` 恒 0 与 OTLP 未推真实 Collector 等水分。
> 3. **拆出 15 项工业级升级条目（`H9, A8–A11, B9–B10, C8–C10, E6, G11, I5, K4–K5`）并重组第 5–8 波四大战役**：保留第 0–4 波历史交付记录，新增全局跨战役前置契约 `H9`（`standard | developer` 双角色 + Owner 签发开发者令牌 + `Developer Lens` 前后端脱敏隔离），执行铁律：**凡前端改动必先过 Figma（`Hs6iSCHD6qytkFfjo9aKDJ`）双态评审，凡落盘 `docs/benchmarks/` 必为 100% 真模型与非泄题真语料实测**。原第 5 波冻结池顺延至第 9 波。

---

## A. 检索与知识管理

### A1. 资料库检索无结构化切块、无语义召回与相关性重排 `P0` `DONE`
- **现状（已升级至工业级 v2）**：在 PR #102 初版闭环基础上完成生产级 v2 重构：彻底移除全部手写 `_CONCEPT_AXES`、词面哈希伪向量、`ts_rank_cd` 与读路径惰性写同步，落地读写彻底解耦的 `knowledge_documents` / `knowledge_parent_chunks`（~1,500 字）/ `search_chunks`（~310 字 + 15% 句重叠 + 跨块自动重复 Markdown 表头）父子分离索引，串联前置多轮指代改写（`server/app/ai/rag/query_rewriter.py`）、PostgreSQL `tsvector` GIN + 精确 Robertson-Walker Okapi BM25（`k1=1.2, b=0.75`，原子维护 `search_term_df` / `search_workspace_stats`）、`BAAI/bge-small-zh-v1.5` 512d `pgvector` HNSW（开启 `hnsw.iterative_scan = 'relaxed_order'` 根治多租户后过滤空洞）、文档级 MaxP `RRF(k=20)` 融合与 `BAAI/bge-reranker-base` ONNX Cross-Encoder 交叉注意力精排，并交付普通用户零术语阅读页 + 开发者令牌门禁（`cp_dev_live_...`）Smoked Obsidian 检索透视抽屉。在 160 篇多格式文档（2,028 子块 / 1,030 父块）与 SHA-256 锁定的 100 题零泄漏盲测集上：Recall@5 `0.7805 → 0.8293 → 0.8780`（超越单路 BM25 `0.8659` 与稠密向量 `0.6585`）、多轮指代追问 Recall@12 `0.5833 → 0.9167`、否定对立 MRR `0.8817 → 0.9022`、超纲拒答空引精确率 `0.1111 → 1.0000`（18/18 零误引，跨租户泄漏 `0`）。
- **代码**：`server/app/ai/rag/knowledge_v2.py`；`server/app/ai/rag/knowledge_indexer/`；`server/app/ai/rag/providers/`；`server/app/ai/rag/query_rewriter.py`；`server/app/api/v1/knowledge.py`；`web/src/interview/library/KnowledgeBaseWorkspace.tsx`；`web/src/interview/library/DeveloperRagDrawer.tsx`；`docs/benchmarks/rag-a1-industrial-v2-20261203.json`。
- **为什么是问题**：已完成父子分离切块、真 Okapi BM25、神经稠密向量与 Cross-Encoder 精排、读写解耦与普通用户/开发者双视角隔离闭环。
- **目标方案**：已完成工业级 v2 升级并合入 `dev`。

### A2. 中文查询理解靠停用词表，泛查句式残留检索词导致零命中 `P0` `DONE`
- **现状（四轮确认）**：**PR #37 + PR #67 已合入 `origin/dev`**。`library_terms` 按长度降序替换停用词，新增显式主题抽取、`is_library_inventory` 有界清单直出与多主题保留。
- **代码**：`server/app/domains/study/context_snapshot.py`；回归测试 `server/tests/test_study_chat_library.py`。
- **为什么是问题**：曾是真实用户事故；主路径已修，长期随 A1 升级为 jieba 分词与词性过滤并固化进 A4 回归集。
- **目标方案**：随 A1 切换 jieba 分词器；已知泛查与口语改写句式并入 A4 评测夹具防退化。

### A3. 命中总数与注入条数落差，无"检索结果完整性"契约 `P1` `DONE`
- **现状（四轮确认）**：PR #37 已给 sources 摘要补齐 `检索词 / 题库命中 / 题库展示 / 面经套题命中 / 学习资料命中` 五字段，清单类请求走确定性直出。
- **代码**：`server/app/domains/study/context_snapshot.py:163-179,216-221`。
- **为什么是问题**：已消除"模型把 Top-N 误当全集"幻觉；残留分页游标能力随 B1 检索工具参数化一并补齐。
- **目标方案**：在 B1 的 `search_bank` 工具 schema 中暴露 `limit/offset` 与 `truncated` 字段，保持现有元数据契约不变。

### A4. 资料库检索无评测集与召回基线 `P0` `DONE`
- **现状（已升级至多格式千块级 v2）**：除保留 72 题 `server/acceptance/library_quality_v1.json` 回归夹具外，新增零项目自指泄漏的工业级多格式检索评测器 `server/acceptance/rag_benchmark_v2.py`：涵盖 160 篇真实 `.pdf` / `.pptx`（含演讲者备注）/ `.docx` / `.xlsx` / `.csv` / `.html` / `.ipynb` / `.py` / `.md` 文档（1,030 父块 / 2,028 子块 + 3 篇跨租户诱饵文档），严格隔离 40 题 `dev_split`（网格校准拒答门控阈值）与 SHA-256 锁定的 100 题六分层 `blind_test_split`（精确标识符 / 中英口语改写 / 否定与条件对立 / 多格式表格与备注 / 多轮指代追问 / 跨学科超纲拒答），在禁外网条件下输出五阶消融报告 `docs/benchmarks/rag-a1-industrial-v2-20261203.json`。
- **代码**：`server/acceptance/rag_benchmark_v2.py`；`server/acceptance/library_quality.py`；`docs/benchmarks/rag-a1-industrial-v2-20261203.json`。
- **为什么是问题**：已建立严格区分 Dev 调参与 Blind-Test 单次盲测、覆盖多格式表格/备注与否定对立的千块级检索基准。
- **目标方案**：已完成工业级 v2 升级并合入 `dev`。

### A5. 跨语言零索引代码骨架与端侧证据检索验证闭环 `P2` `DONE`
- **现状（已闭环）**：完成 Python / TypeScript / Go（`hashicorp/raft@dd4346db`）/ Rust（`tokio-rs/mini-redis@3d93b42b`）四语言真实仓库「测→修→复测」闭环：① 新增 `packages/codekit/codekit/skeletons.py` 并接入 `sources.py` / `fast_repo.py`，根治 Python `read_skeletons` 先脱敏后 `ast.parse` 导致含 `token` 参数名文件返回 0 符号、Go Receiver 方法（`func (r *Raft) ...`）漏检、Rust `pub(crate)`/`enum`/`trait`/`impl` 漏检及 TS 箭头函数与 40 符号截断四项缺陷（四语言抽检符号覆盖分别升至 Python `20→45`、TS `114→176`、Go `40→139`、Rust `36→73`，0 符号文件 `4→0`；全字段先脱敏后截断防列边界密钥泄漏）；② 实测暴露快速取证收尾超时 `15s` 误杀 `qwen4-max`（8/28 降级）与 6k 观测截断，将 `AgentBudgetFuse.resolve_finalize_timeout()` 快速路径上调至 `20–45s`（合并收尾+JSON修复 `≤30s`，外层 `query_local_code_evidence` WSS RPC 同步对齐 `135s` `< 165s` 工作流预算）并为 `run_edge_evidence_query` 补齐 `max_observation_chars=24_000`；③ 在 SHA-256 锁定的 28 题四语言盲测集（每语言 6 道深挖 + 1 道反事实不存在陷阱，`tasks_sha256=317526fe3f3a6ed3`，脚手架预算 `90s/90k`，实测全部 56 次运行墙钟 `≤44.6s`）上跑完双档异构盲评：Economy（`deepseek-v4-flash` → `qwen4-max` 判）可答题 `24/24 (100%)`、反事实诚实拒答 `4/4 (100%)`（严格空 `findings` `2/4`，总计 `26/28 = 92.86%`）、磁盘核验引用 `169/169 (100% 零伪造)`、`degraded=0`、P50 `17.3s`；Flagship（`qwen4-max` → `deepseek-v4-pro` 判）严格总通过 **`28/28 (100.0%)`**（含 `4/4` 反事实空 `findings`）、磁盘核验引用 `182/182 (100% 零伪造)`、`degraded=0`、P50 `30.7s`。
- **代码与回执**：`packages/codekit/codekit/skeletons.py`、`packages/codekit/codekit/sources.py`、`packages/codekit/codekit/fast_repo.py`、`packages/cli/interviewbuddy_cli/local_agent.py`、`packages/cli/interviewbuddy_cli/edge_evidence_agent.py`、`server/acceptance/fixtures/edge_crosslang_a5_v1.json`、`server/acceptance/edge_crosslang_a5_bench.py`、`docs/benchmarks/edge-crosslang-a5-20261219.json`、`docs/benchmarks/edge-crosslang-a5-20261219.md`。
- **为什么是问题**：已完成四语言零索引骨架提取、端侧实跑取证、磁盘逐行反伪造核验与反事实拒答闭环（注：跨文件动态调用图与多作者归因仍属按需探测边界，未引入重型常驻索引）。
- **目标方案**：已完成并合入 `dev`。

### A6. 记忆召回无相关性排序 `P1` `DONE`
- **现状（已升级至 pgvector 神经重排 v2）**：在 PR #103 三维联合排序基础上，为 `memory_items` 新增持久化 512 维 `embedding_512` `pgvector` HNSW 索引（写入/更新时自动计算 `BAAI/bge-small-zh-v1.5` 向量），将 `server/app/ai/memory/long_term/ranking.py` 升级为真实 Bi-Encoder 余弦相似度 + `BAAI/bge-reranker-base` Cross-Encoder 相关性打分 × 重要度 × 分类型半衰期时间衰减（彻底移除手写概念同义词轴依赖）。
- **代码**：`server/app/ai/memory/long_term/ranking.py`；`server/app/ai/memory/long_term/budget_assembler.py`；`server/app/models/memory.py`；`server/migrations/20261203_battle1_kb_rag_v2.sql`；`server/tests/test_battle1_indexer_and_memory_vectors.py`。
- **为什么是问题**：已消除"唯近因陷阱"与手工同义词表局限，实现真实神经语义唤醒与长期目标锚定。
- **目标方案**：已完成神经向量化升级并合入 `dev`。

### A7. 代码证据检索标识符硬剪枝 + 文件名 Top-100 截断 + 面经/笔记全表拉内存扫描 `P1` `DONE`
- **现状**：① `server/app/domains/study/evidence_search.py:149-150` 写死 `if self.identifiers and not exact: return 0`，提问含大小写微差或顺手带的英文词被判为标识符后直接**整文件归零**；② `domains/study/project_evidence/:217-221` 仅按文件名排序取前 100 才打开读内容，业务语义提问未命中文件名则直接漏检；③ `server/app/domains/study/context_snapshot.py:186-214` 把整个 workspace 的 `ImportSession` 和 `StudyNote` 全量拉进 Python 内存遍历子串。
- **代码**：`server/app/domains/study/evidence_search.py:146-157`；`server/app/domains/study/project_evidence/matcher.py:213-242`；`server/app/domains/study/context_snapshot.py:186-214`。
- **为什么是问题**：代码问答漏召回与内存抖动的直接根因，面试官审阅检索代码一眼就能抓到的硬伤。
- **目标方案**：① 第 0 波顺手把 `return 0` 改为高权重加分项并补回归测试；② 第 2 波将代码候选筛选改为内容倒排/块索引替代"仅文件名 Top-100"；③ 面经与笔记检索下推 PG 索引（与 A1 `search_chunks` 合一）。

### A8. 多格式版面感知解析入库与 Small-to-Big 异步租约索引管线（升级 `H4`/`A1` 摄入层） `P0` `DONE`
- **现状（已闭环）**：PR #135（`502163b`）已落地 100% 宽松协议多格式版面感知解析（`KNOWLEDGE_POLICY` 50MB/300 页/50 万字，覆盖 PDF/PPTX/DOCX/XLSX/CSV/HTML/EPUB/IPYNB/OCR/代码 AST）与 Small-to-Big 父子分离异步索引（`knowledge_parent_chunks` ~1500 字 + `search_chunks` ~310 字 + 15% 句重叠 + 跨块表头复写），并补齐独立 `project_worker` 的 `process_next_knowledge_index_job`（`FOR UPDATE SKIP LOCKED` + `fencing_token`）租约排水，隔离 PG16 复验全绿。
- **代码**：`server/app/platform/documents/markdown/`；`server/app/platform/documents/policy.py`；`server/app/ai/rag/knowledge_indexer/`；`server/app/models/knowledge.py`；`web/src/interview/library/`。
- **为什么是问题**：纯文本提取 PDF 会直接击穿标题树、双栏顺序、表格表头与扫描件内容，导致召回大面积塌陷；查询热路径同步写块与全表 TOAST 解压在高并发或长文档场景下尾延迟飙升至秒级，且无法扩展为多格式学习资料库。
- **目标方案**：在 `KNOWLEDGE_POLICY` 受限子进程内完成 100% MIT/Apache-2.0/BSD 多格式结构化 Markdown 提取（PDF/PPTX/DOCX/XLSX/CSV/EPUB/HTML/IPYNB/JSON/XML/ZIP/图片 OCR/多语言代码 AST）；由常驻 Worker 通过 PG 租约 + Fencing Token 异步切分 `knowledge_parent_chunks`（1200–1800 字）与 `search_chunks`（280–350 字 + 15% 句界重叠 + 跨块自动复写 Markdown 表头），事务增量维护 `search_term_df` 与 `search_workspace_stats`，彻底移除读路径同步写，并按 Figma `03.8`/`03.9` 完成知识库前端交付并合入 `dev`。

### A9. 真神经网络 Hybrid RAG：精确 Okapi BM25 + Iterative-Scan HNSW + 真 Cross-Encoder + 门控 Pre-RAG 改写（重做 `A1` 检索层） `P0` `DONE`
- **现状（已闭环）**：PR #135/138/152 已合入 `dev` 并落地纯只读四阶段真神经 Hybrid RAG v2：门控多轮指代改写（`server/app/ai/rag/query_rewriter.py`）+ 精确 Robertson-Walker Okapi BM25（`k1=1.2, b=0.75`，事务增量维护 `search_term_df`/`search_workspace_stats`）+ `BAAI/bge-small-zh-v1.5` 512d `pgvector` HNSW（`hnsw.iterative_scan=relaxed_order`）+ 文档级 MaxP `RRF(k=20)` + `BAAI/bge-reranker-base` Cross-Encoder 精排与 Dev 标定阈值，以及前端深色 `DeveloperRagDrawer`（`embed_text_256` 最后一处路由引用将于第 7 波 `B10` 彻底清除）。
- **代码**：`server/app/ai/rag/providers/`；`server/app/ai/rag/query_rewriter.py`；`server/app/ai/rag/knowledge_v2.py`；`server/app/api/v1/knowledge.py`；`web/src/interview/library/`。
- **为什么是问题**：面试官只要点开旧版 `ai/rag/` 前 130 行或追问「PG 原生全文检索如何存全局 DF / 否定句怎么分辨 / 为何 37 维词表全是本项目术语」，会当场判定为面向测试集作弊的玩具级 RAG。
- **目标方案**：彻底删除 `_CONCEPT_AXES`、`embed_text_256` 与 9 权重伪精排；实现纯只读四阶段流水线——① 首轮 0ms 直通、多轮含指代/省略按需结构化改写；② PG `tsvector` GIN 粗筛 + 基于真实 $(N, \text{avgdl}, \text{df})$ 的精确 Okapi BM25（$k_1=1.2, b=0.75$）$\parallel$ `pgvector 0.8+` `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` 向量召回；③ `RRF(k=60)` + 真神经网络 Cross-Encoder 精排与 Dev 集标定 Sigmoid 阈值 $\tau$；④ 回表聚合同文档最多 3 个互补父块并严格执行 `workspace_id == current_workspace.id`（`include_public=False`）与开发者 `_debug` 裁剪。

### A10. 记忆三维排序去假向量并下推持久化 PG HNSW（升级 `A6`） `P1` `DONE`
- **现状（已闭环）**：PR #135（`502163b`）已合入 `dev`，为 `memory_items` 新增持久化 512 维 `embedding_512` 列与 `pgvector` HNSW 索引（对接 `ai/rag/providers` 真神经向量），替代旧 256 维假哈希向量与 Python 内存重算，隔离 PG16 `test_a6_persistent_memory_embeddings_and_pgvector_recall` 复验通过，已解锁第 6 波 `C8`。
- **代码**：`server/app/models/memory.py`；`server/app/ai/memory/long_term/ranking.py`；`server/app/ai/memory/long_term/budget_assembler.py`；`server/migrations/20261203_battle1_kb_rag_v2.sql`。
- **为什么是问题**：依赖假哈希向量与泄题概念轴的记忆相关性排序在真实跨行业/长尾记忆场景失真，且 Python 内存全量重算随记忆增长线性劣化，同时也阻塞了 `C8` 基于语义近邻的记忆冲突检测。
- **目标方案**：`MemoryItem` 写入/更新时持久化 512 维真实神经网络向量并由 PG HNSW 下推近邻召回，结合 Importance 与 TimeDecay 输出三维排序，随战役 1 合入 `dev` 解锁第 6 波 `C8`。

### A11. 千块级多格式真实语料盲测集与 Dev/Blind 物理隔离门控标定（重做 `A4`） `P0` `DONE`
- **现状（已闭环）**：PR #135（`502163b`）已交付 `server/acceptance/rag_benchmark_v2.py` 与 `docs/benchmarks/rag-a1-industrial-v2-20261203.json`：160 篇多格式跨领域真语料（1,030 父块 / 2,028 子块，`careerpilot_self_referential_leakage: false`）、物理隔离 40 Dev（阈值标定 `MIN_CE_ANSWERABLE_SCORE=0.2, MIN_CE_KEEP_SCORE=0.018`）与 SHA-256 锁定 100 题 Blind Test（`73bc1b5d...`）五阶消融，Recall@5 `0.8780`（超越单路 BM25 `0.8659`）、多轮追问 Recall@12 `0.5833 → 0.9167`、否定 MRR `0.8817 → 0.9022`、超纲空引精确率 `0.1111 → 1.0000`、跨租户泄漏 `0`。
- **代码**：`server/acceptance/rag_benchmark_v2.py`（待建）；`docs/benchmarks/rag-a1-industrial-v2-*.json`（待产出）。
- **为什么是问题**：没有千块级多格式非泄题真实语料与 Dev/Blind 严格隔离标定，就无法证明真神经网络 Hybrid RAG 的真实收益，也极易落入面向测试集调参的过拟合质疑。
- **目标方案**：构建 ≥ 150 篇真实多格式跨领域文档（覆盖 PostgreSQL/Redis/Kafka/Raft/K8s/Python/vLLM/PRD/金融 SaaS 等，包含真实 `.pdf` 表格、`.pptx` 演讲者备注、`.xlsx`、`.docx`、代码与 `.md`，≥ 1,500 子块，0 自指词表）；物理隔离 Dev（40 题，仅用于 PR 曲线标定 Cross-Encoder Sigmoid 阈值 $\tau_{\text{keep}}/\tau_{\text{answerable}}$）与 SHA-256 锁定 Blind Test（≥ 100 题，含否定反转、跨页表格、多轮代词追问与纯中文专有超纲题），在真 `fastembed` ONNX + 真 PG16 上一次出分落盘五阶段消融报告。

---

## B. Agent 编排与自主性

### B1. 无自主 Tool-Calling 循环，模型无法按推理动态取证 `P0` `DONE`
- **现状（已闭环）**：PR #104（`0b7654b`）已合入 `dev`。落地 `server/app/ai/harness/loop/react.py` 与 `server/app/ai/harness/tools/registry.py` 受限 ReAct 循环：提供 5 个工作区级 `READ_ONLY` 取证工具（`search_bank` / `read_note` / `search_code` / `read_file_lines` / `get_user_memory`，含逐级 `lstat` 防软链接穿越与私钥脱敏），施加 `max_rounds<=5`、`max_tool_calls<=12`、`max_total_tokens<=16k` 与墙钟超时硬预算，参数校验失败或超时统一转为结构化 `error observation` 自愈，收束轮保留静态 `tools` 传 `tool_choice='none'` 配合固定 `round=k` `ObservationMasker` 保护 Prefix KV-Cache。
- **代码**：`server/app/ai/harness/loop/react.py`；`server/app/ai/harness/tools/registry.py`；`server/app/domains/study/chat/orchestrator.py`；`server/tests/test_b1_bounded_react.py`。
- **为什么是问题**：已确立"确定性工作流保评价公正、受限 ReAct 保探索灵活"的生产级架构边界。
- **目标方案**：已完成并合入 `dev`。

### B2. 意图路由纯正则且前后端分叉，长尾表达静默漏判 `P1` `DONE`
- **现状（已闭环）**：PR #110（`8151e41`）已合入 `dev`。建立双端 SHA-256 对齐的 `server/app/ai/harness/routing/intent_routing_v1.json`（全量采用引擎无关 ASCII 环视 `(?<![A-Za-z0-9_])...(?![A-Za-z0-9_])` 消除 JS/Python `\b` 词边界分叉），落地 `server/app/ai/harness/routing/router.py` 三级混合路由（0ms 确定性规则 → 2.8s/120-token 受限 Flash Strict Schema 分类与离线校准原型回退 → `<0.55` 低置信度/多工作流竞争澄清反问），将 `workspace_lock` 升级为 `FOR NO KEY UPDATE` 无阻塞落库 `DecisionRecord`；在 40 例零泄漏盲测集上 Macro-F1 从 `0.3324` 提升至 `0.9693`（`+0.6369`，口语长尾 `0.0000→0.8788`）。
- **代码**：`web/src/interview/chat/intent_routing_v1.json`；`server/app/ai/harness/routing/router.py`；`docs/benchmarks/archive_v1_synthetic/routing-b2-hybrid-20261202.json`；`server/tests/test_b2_hybrid_routing.py`。
- **为什么是问题**：已消除前后端规则漂移与长尾口语静默漏判。
- **目标方案**：已完成并合入 `dev`。

### B3. 模拟面试工作流仍为固定 6 步线性推进，缺基于作答表现的条件状态跳转 `P1` `DONE`
- **现状（已闭环）**：PR #111（`fd349f1`）已合入 `dev`。新增 `ai/harness/workflow/` 与 Figma `ConditionalWorkflowBanner`（Node `72:171`），将 `mock` 模拟面试升级为由确定性信号驱动的条件状态图（覆盖题意澄清保持 `≤1`、脚手架提示 `≤1`、缺机制定向追问 `≤2`、达上限推进 `CAP->ADVANCE`、跨关提前收敛复盘 `converge` 与达标推进，采用 `live_conditional_state` 事件派生与 `stage_accepted_pairs` 保留乐观锁纯净性），并同步落地 `project` 代码深挖四态证据密度状态图。
- **代码**：`server/app/ai/harness/workflow/session_mode.py`；`server/app/domains/study/mock_interview.py`；`web/src/interview/chat/ConditionalWorkflowBanner.tsx`；`server/tests/test_b3_b4_conditional_workflow.py`。
- **为什么是问题**：已完成有界回环条件状态图升级并严守乐观锁与"LLM 不直写状态"红线。
- **目标方案**：已完成并合入 `dev`。

### B4. 模拟面试多轮靠"对话粘性"正则维持，无显式会话模式 `P2` `DONE`
- **现状（已闭环）**：PR #111（`fd349f1`）已合入 `dev`。在 `StudySession` 新增带数据库 CHECK 约束的持久化 `active_mode` 字段（`free | interview | mock | project`）及幂等迁移 `server/migrations/20261202_b4_session_active_mode.sql`，移除脆弱的排除词正则粘性与隐式僵尸面试接管，模式退出统一走显式 `PATCH` 动作（同事务协同暂停运行中工作流）或全句锚定退出口令。
- **代码**：`server/app/models/study_chat.py`；`server/migrations/20261202_b4_session_active_mode.sql`；`server/app/api/v1/study_chat.py`；`server/tests/test_b3_b4_conditional_workflow.py`。
- **为什么是问题**：已根治候选人正常说"我解释一下思路 / 怎么理解题意"被误伤踢出面试态的缺陷。
- **目标方案**：已完成并合入 `dev`。

### B5. evolution 策略闭环硬编码熔断，无在线实验能力 `P2` `ACCEPTED`
- **现状**：候选生成与离线投影评估已实现，`evolution_activation_enabled` 恒 `False`，无在线 A/B 与自动回滚。
- **代码**：`server/app/domains/learning/evolution.py:337-363`；`server/app/config.py:98-100`。ADR 见 `docs/adr/0005`。
- **为什么是问题**：单用户/小样本场景下离线投影不具备因果推断效力，强行自动激活污染学习路径风险极高，当前 fail-closed 熔断是完全正确的工程决策。
- **目标方案**：维持 `ACCEPTED`；面试时主动阐述"为何在缺少在线随机对照样本与守护指标自动回滚前必须熔断策略自演化"。

### B6. 追问建议/学习计划纯规则，无模型重排个性化 `P2` `ACCEPTED`
- **现状**：`server/app/domains/assessment/followup.py` 7 类 Gap 规则表与 `server/app/domains/learning/planner.py` 缺失评分项映射均为纯确定性代码。
- **代码**：`server/app/domains/assessment/followup.py:1-55`；`server/app/domains/learning/planner.py:17-113`。ADR 见 `docs/adr/0006`。
- **为什么是问题**：牺牲了部分长尾灵活性，但换来了学习计划与失分证据 100% 可追溯、零幻觉派单。
- **目标方案**：维持 `ACCEPTED`；待题池难度标定（D3）成熟后再评估"确定性候选召回 + 轻量重排"。

### B7. LLM 网关拒绝流式 `tool_calls`、直塞厂商私有字段、每次请求新建连接且无并发安全返回契约 `P0` `DONE`
- **现状（已闭环）**：PR #80（`641d056`）已合入 `dev`。① `ChatCompletionStream` 支持受控 `allow_tools` 按 `index` 增量拼装 `tool_calls`（含槽位数与参数字节上限保护）及双字段 `reasoning_content` / `reasoning` 进展保活；② `server/app/ai/llm/dialect.py` 声明式隔离 OpenAI / DeepSeek / Qwen / Gemini / Anthropic 兼容网关方言参数；③ `server/app/platform/security/outbound.py` 实现绑定 `VettedDialTarget.allowed_ips` 的进程级 Keep-Alive 连接池，DNS IP 轮转或切换时仅驱逐 `is_idle()` 空闲连接而不误杀在途 SSE 流；④ `domains/study/chat/` 引入基于 `asyncio.Event` 的后台合并刷盘协程 `_draft_flusher`（68 项专项测试 + 全量 CI 通过）。
- **代码**：`server/app/ai/llm/stream.py`；`server/app/ai/llm/dialect.py`；`server/app/platform/security/outbound.py`；`server/app/domains/study/chat/orchestrator.py`；`server/tests/test_b7_streaming_tools_dialect_pool.py`。
- **为什么是问题**：已全面打通流式工具调用、多厂商方言、防重绑定长连接复用与异步草稿落库底座。
- **目标方案**：已完成并合入 `dev`（供第 3 波 `B1` Bounded ReAct Loop 直接调用）。

### B8. 结构化输出停留在 `json_object` + 扫括号，缺受限解码（Structured Outputs）与多轮工具观察压缩 `P1` `DONE`
- **现状（已闭环）**：PR #82（`80b6759`）已合入 `dev`。① 新增 `server/app/ai/llm/structured_output.py` 与 `AgentAdapter.complete_structured()`：将 Pydantic 模型递归编译为 OpenAI Strict `json_schema`（`additionalProperties: false`、全字段 `required`、保持非空默认值类型不误包 `null`、剥离 `$ref` 同级关键字并拒绝无类型 `Any`），遇显式 `response_format` 400 拒止自动按 0 消耗释放预留、写入 `(provider, base_url, model)` 负向能力缓存并降级 `json_object`，支持有界字段路径级 `repair_shots` 并聚合跨尝试真实 `usage`；`server/app/domains/study/notes.py`、`server/app/domains/bank/rewrite.py`、`server/app/api/v1/memory.py` 已迁入统一护栏；② 新增 `server/app/ai/harness/context/masking.py`（`bound_tool_output` 头尾限流 + `ObservationMasker` 保留 `tool_call_id`、`status=ok|error` 且固定 `round=k` 不破坏 Prefix KV-Cache 的历史工具观察折叠）。
- **代码**：`server/app/ai/llm/structured_output.py`；`server/app/ai/harness/context/masking.py`；`server/app/ai/llm/adapter/client.py`；`server/tests/test_b8_structured_and_masking.py`。
- **为什么是问题**：受限解码护栏与多步工具观察压缩组件已就绪。
- **目标方案**：已完成并合入 `dev`。

### B9. 自适应面试条件状态图去正则化——领域无关结构化语义信号与双态教练 UI（重做 `B3`） `P0` `DONE`
- **现状（已闭环）**：彻底删除 `_MECHANISM_PRIMITIVES_RE`/`_TRADEOFF_BOUNDARY_RE` 等后端黑话正则，新增 `server/app/ai/harness/workflow/semantic_signals.py`（`MockAnswerSemanticSignals` + `study_chat.mock_semantic_signal_v1`），由受限小模型输出全行业中立结构化语义信号再交纯确定性 Python 状态机决策，前后端（`server/app/api/v1/study_chat.py` + `web/src/interview/chat/ConditionalWorkflowBanner.tsx`）按 `H9` 双角色脱敏（普通用户零内部枚举码，开发者保留深色 `Developer Lens`）。28 例跨行业（算法/产品/金融/前端/后端）+ 对抗否定陷阱盲测集在真实 `deepseek-v4-flash` 上实测准确率 `96.43%`（27/28，对比旧正则 `46.43%`，+50.0%），对抗否定陷阱 `5/5 (100%)` 零误通关（旧正则 `0/5` 且 `4/5` 误通关），P50 `2042.57ms`。
- **代码**：`server/app/ai/harness/workflow/session_mode.py`；`server/app/domains/study/mock_interview.py`；`web/src/interview/chat/ConditionalWorkflowBanner.tsx`。
- **为什么是问题**：考算法推导、产品方案或任何非后端垂直领域题时，候选人答得再深刻也会因不含「锁/幂等」被卡关；反过来胡写一句「我不懂幂等和事务，不知道有什么权衡和代价」竟直接命中机制词 + 权衡词通关——属于面试一翻源码即暴雷的典型「正则伪智能」。
- **目标方案**：先经 `/grill-me` 与 Figma（`Hs6iSCHD6qytkFfjo9aKDJ`）双态 UI 评审再编码；坚守「LLM 不直写状态机」，改为复用 `B8 complete_structured` 由受限小模型输出全行业中立的结构化语义评估信号（题意澄清意图、受阻求助、核心机制覆盖度、权衡边界意识、提前收敛条件），再交纯确定性 Python 状态机执行转移与乐观锁持久化；普通用户界面只展示自然教练反馈，底层信号树收归 `Developer Lens`。

### B10. 三级混合意图路由去 `embed_text_256` 假原型与真轻量 LLM 实测闭环（重做 `B2`） `P1` `DONE`
- **当前结果**　[12 月 15 日精简凭证](docs/benchmarks/routing-b10-live-20261215.json) 对应 108 条盲测。23 条走确定性规则，71 条走 `deepseek-v4-flash`，14 条走澄清。共发出 73 次 HTTP 请求。命中 105/108（97.22%），Macro-F1 为 `0.9677`，旧规则为 `0.3206`。三条误路由为 `B31`、`B95`、`B98`。进程内路由缓存复测命中 71/71，P95 为 0.19 ms，未再次请求模型。该数字仅衡量本地重复查询。
- **复核入口**　[后端路由器](server/app/ai/harness/routing/router.py)、[前端规约](web/src/interview/chat/intent_routing_v1.json)、[评测与公开字段](server/acceptance/routing_b2_eval.py)、[汇总与复跑边界](docs/CURRENT_RELEASE.md#b10)。历史三组对比单独保留。
- **为什么是问题**：依赖已废弃的 `embed_text_256` 泄题向量，且所谓混合路由从未在真实轻量模型上验证过分类准确率与延迟分布，无法作为生产级路由指标背书。
- **目标方案**：彻底移除 `embed_text_256` 耦合；升级为「Tier-1 确定性高置信规则 → Tier-2 真轻量模型 Strict Schema 分类（配 LRU/语义短缓存控延迟与成本；离线无网时诚实回退本地 ONNX Embedding 原型并显式标记模式）→ Tier-3 低置信澄清反问」；扩充跨行业口语盲测集（≥ 100 例）并在真实轻量 LLM 上落盘真实 Macro-F1 与路由 P50/P95 延迟。

---

## C. 上下文工程与记忆

### C1. token 计数用 UTF-8 字节估算，"保守上界"对英文与代码不成立 `P1` `DONE`
- **现状（已闭环）**：PR #81（`333d9f7`）已合入 `dev`。新增模型感知零外网 `TokenCounter`（`server/app/ai/harness/context/token_counter.py`）：通过 `_has_local_tiktoken_cache` 先验核对本地 SHA-1 词表缓存文件，命中原生 OpenAI 模型族时启用精确 `o200k_base` / `cl100k_base` 分词（`exact=True`），冷缓存或第三方/中继模型 0ms 零网络降级至校准亚词估算（`exact=False`）并在 `billing_ceiling` 自动叠加安全裕度，同时统一归一化 `ToolCallItem` 与 `tools` 结构开销；`ADR-0004` 已正式演进为 `SUPERSEDED`（145 项测试通过）。
- **代码**：`server/app/ai/harness/context/token_counter.py`；`server/app/ai/llm/billing/ledger.py`；`server/app/domains/study/chat/orchestrator.py`；`docs/adr/0004-utf8-byte-token-budget.md`；`server/tests/test_c1_token_counter.py`。
- **为什么是问题**：已消除中文窗口严重浪费与代码/符号预留低估问题，且根除运行期隐式联网风险。
- **目标方案**：已完成并合入 `dev`。

### C2. 长对话机械截断，关键约束静默丢失，无 Schema 化滚动摘要 `P1` `DONE`
- **现状（已闭环）**：PR #120（`6bbca6f`）已合入 `dev`。新增 `server/app/ai/memory/short_term/rolling_summary.py` 实现确定性 `Pinned Facts`（支持否定词/更正表达自动驱逐旧矛盾槽位）与固定 Epoch 块结构化 `RollingSummary`（同 Epoch 内 `16/16` 次前缀零漂移以保护 `C3` KV-Cache），并在 `fit_c2_messages` 按优先级分级退让；24 轮三档预算（3000/4200/6000）约束保留率由 `0/7 (0.0%)` 提升至 `7/7 (100.0%)`。
- **代码**：`server/app/ai/memory/short_term/rolling_summary.py`；`server/app/domains/study/chat/orchestrator.py`；`docs/benchmarks/archive_v1_synthetic/c2-long-context-retention-20261203.json`；`server/tests/test_c2_d6_context_memory.py`。
- **为什么是问题**：长程模拟面试或项目深挖中，用户交代过的职责边界、目标岗位约束与已排除方案一旦被硬截断，助手就会反复车轱辘话，丧失多轮连贯性。
- **目标方案**：已完成并合入 `dev`。

### C3. 无 Prefix Prompt Caching 与确定性评分缓存，稳定前缀每轮重复付费与重算 `P1` `DONE`
- **现状（已闭环）**：PR #117（`e538850`）已合入 `dev`。保持静态系统前缀 + 工具定义不变并用动态片段后置装配，按供应商精确适配 Anthropic `cache_control: ephemeral` 与 OpenAI `prompt_cache_key`，在 `AgentMetric` / `TraceSpan` 落库 `cached_tokens` / `cache_savings_cny`；新增 PostgreSQL `assessment_judge_cache` 按五元组哈希零调用复用评分结果。实测热轮次缓存命中率均值 `85.69%`，批改外部调用 `25→5`（`-80%`）且 `25/25` 零漂移。
- **代码**：`server/app/ai/llm/adapter/client.py`；`server/app/ai/llm/dialect.py`；`server/app/domains/assessment/grading/cache.py`；`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`；`server/tests/test_c3_prefix_and_grading_cache.py`。
- **为什么是问题**：Agent 多轮循环（5 轮工具调用）中前 $k$ 轮上下文高度重合，若前缀缓存命中率为 0，输入 token 成本与 Prefill TTFT 会随轮数呈 $O(N^2)$ 爆炸——这是面试官考察"Token 经济学"的核心题。
- **目标方案**：已完成并合入 `dev`。

### C4. 记忆整理与时间衰减已实现，自动整理冻结 `P2` `DONE`
- **现状**：召回按时间衰减排序，显式手动整理可以生成合并或冲突建议。按 ADR 0020，自动整理对旧授权也关闭。
- **代码**：`server/app/ai/memory/long_term/ranking.py`、`server/app/ai/memory/long_term/dreaming.py`、`server/tests/test_product_boundary.py`。
- **为什么是问题**：排序降权不会删除陈旧事实，批量改写可能伤及有效记忆。
- **目标方案**：分别核对撤回后不再召回、冲突处置与手动审批。重新开启自动整理需要另行决策。

### C5. 记忆治理与聊天主链路割裂，且缺自动冲突演化与只读接口纯洁性 `P0` `DONE`
- **现状（已闭环）**：PR #101（`a5242e3`）已合入 `dev`。彻底移除 `GET /memory` 只读查询接口内的写库副作用（归位至考试完成钩子），建立带 Token 预算的 `build_memory_context` 将全类型已确认 `ACTIVE` 记忆带来源标签接入 `study_chat` 与 `get_user_memory`（严格隔离 `CANDIDATE`），新增回合后异步候选提取与 `SINGLETON_SLOTS` 同槽位冲突检测（自动关联 `supersedes_id`，确认后原子切换 `SUPERSEDED` 并级联失效下游依赖）。
- **代码**：`server/app/ai/memory/long_term/budget_assembler.py`；`server/app/api/v1/memory.py`；`docs/benchmarks/memory-c5-lifecycle-20261202.json`；`server/tests/test_c5_bidirectional_memory.py`。
- **为什么是问题**：已实现"只读零副作用、候选隔离防污染、冲突原子更替与撤回即刻清零"的双向记忆闭环。
- **目标方案**：已完成并合入 `dev`。

### C6. 练习题干裸拼 Python 列表字面量 `P0` `DONE`
- **现状（已闭环）**：PR #77（`03c189a`）已在 `domains/learning/feedback/` 引入 `_format_context_notes`，将 `str` / `list[str]` 规范化去重并渲染为 Markdown 项目符号列表，彻底消除 `['...']` 源码字面量拼入用户题干与冻结快照的缺陷（36 项隔离测试通过）。
- **代码**：`server/app/domains/learning/feedback/submission.py`；`server/tests/test_c6_practice_prompt_notes.py`。
- **为什么是问题**：已消除展示与快照污染缺陷。
- **目标方案**：已完成并合入 `dev`。

### C7. 多轮对话与动态检索被 `json.dumps` 塞进单条 `user` 消息，破坏角色边界、工具协议与前缀缓存 `P0` `DONE`
- **现状（已闭环）**：PR #79（`e4dbe51`）已合入 `dev`。全仓 61 个模块完成净切（Clean-Cut）升级：`AgentAdapter.complete(messages, tools=...) -> LLMCallResult` 彻底取代 `(system, user)` 双字符串 `chat_with` / `chat` 与可变实例属性 `self.last_*`；`study_chat.fit_messages` 还原原生 `system / user / assistant / tool` 角色序列、预留输出天花板 `reserve`、把动态 `materials` 经 `source_json` 标签防逃逸挂载于末轮并保持静态前缀稳定，`ADR-0012` 已置为 `ACCEPTED`（全量 2,000+ 隔离测试通过）。
- **代码**：`server/app/ai/llm/adapter/client.py`；`server/app/domains/study/chat/orchestrator.py`；`docs/adr/0012-native-multiturn-gateway-and-focused-workflow-scope.md`。
- **为什么是问题**：已终结单条 `user` JSON 硬塞历史与实例可变状态并发竞态两大反模式。
- **目标方案**：已完成并合入 `dev`。

### C8. 双向记忆异步结构化提取与基于 PG HNSW 的语义 NLI 冲突演化（重做 `C5`） `P0` `DONE`
- **现状（已闭环）**：彻底删除 `_CHAT_TURN_RULES`/`_CORRECTION_CUE_RE` 正则与 10 槽写死限制，新增 `server/app/ai/memory/long_term/extractor.py`（`memory.extract_v2`）与 `server/app/ai/memory/long_term/nli_resolver.py`（`memory.nli_v1`），回合结束后异步非阻塞抽取开放域用户事实，经 `A10` 512 维 `pgvector` HNSW 召回近邻 `ACTIVE` 记忆并做结构化语义 NLI 判定（`ADD | SUPERSEDE | NOOP`），坚守人工确认（`CANDIDATE → ACTIVE`）与级联失效护栏，按双角色向普通用户脱敏内部槽位与置信度。28 例跨行业盲测集在真实 `deepseek-v4-flash` + 隔离 PG16 HNSW 上实测抽取 `16/16 (100%)`、PG HNSW Top-1 召回 `100%`、开放域 NLI 判定 `12/12 (100%)`（`SUPERSEDE 5/5`、`NOOP 4/4`、`ADD 3/3`）。
- **代码**：`server/app/ai/memory/long_term/budget_assembler.py`；`server/app/api/v1/memory.py`；`server/tests/test_c5_bidirectional_memory.py`。
- **为什么是问题**：真实对话中用户以自然口语表达背景、偏好与纠正时正则漏提率极高，且非预设 10 个槽位之外的语义矛盾完全无法识别与演化，不具备全行业泛化能力。
- **目标方案**：回合结束后异步（不阻塞流式首字）通过 `B8 complete_structured` 抽取跨行业高价值用户事实候选，依托 `A10` 落地的 `memory_items.embedding_512` PG HNSW 召回存量相近 `ACTIVE` 记忆并做结构化 NLI 冲突/替代判定（`ADD | SUPERSEDE | NOOP`）；严守人工确认（`CANDIDATE → ACTIVE`）与 `invalidate_memory_dependents` 级联失效护栏，并按双角色契约向普通用户隐藏槽位键名与置信度分数。

### C9. 长对话 `Pinned Facts` 与 `Rolling Summary` 去正则化及真实长对话盲测（重做 `C2`） `P1` `DONE`
- **现状（已闭环）**：彻底删除 `server/app/ai/memory/short_term/pinned_facts.py` 的 5 条固定正则，保留 `EPOCH_CHUNK_SIZE=6` 分块保 KV-Cache 与三级预算退让骨架，升级为 `study_chat.pinned_facts_extract`（`PinnedFactDeltaBatch`：`UPSERT | SUPERSEDE | REMOVE`）与确定性规范槽位归并。新建 4 行业×24 轮（96 轮 / 24 约束 + 4 次中途反转，零正则诱饵）自然长对话盲测集在真实 `deepseek-v4-flash`（58 次实调）上实测紧预算保留率 `24/24 (100.0%)`（旧截断 `4/24 = 16.67%`，+83.33 pp）、反转约束剔除 `4/4 (100%)`、压缩比 `2.62x`（省 `61.77%` Token）、同 Epoch 前缀字节稳定率 `100.0% (64/64)`（如实记录 3/28 Epoch 摘要回退确定性兜底）。
- **代码**：`server/app/ai/memory/short_term/rolling_summary.py`；`docs/benchmarks/archive_v1_synthetic/c2-long-context-retention-20261203.json`；`server/tests/test_c2_d6_context_memory.py`。
- **为什么是问题**：只靠 5 条正则抓取长对话约束在自然多行业表达下极易漏提或误提，用贴合正则编写的合成剧本跑出 `100%` 保留率属于典型自证循环，经不起面试深挖。
- **目标方案**：保留 Epoch 分块（同 Epoch 内前缀零漂移保护 KV-Cache）与三级预算裁剪骨架，将约束提取与否定更正冲突消解升级为真实结构化抽取；构建覆盖多行业自然表达的真实长对话盲测集，在真 LLM 上重新评测并落盘诚实的长程约束保留率与压缩比报告。

### C10. 真实上游 Prefix Prompt Caching 命中率与账单节省配对实测（补实 `C3`） `P1` `DONE`
- **现状（已闭环）**：旧合成报告已归档至 `docs/benchmarks/archive_v1_synthetic/`，新建零 `MockTransport`/零 `synthetic_transport` 的 `server/acceptance/c10_prefix_cache_live_bench.py` 在真实上游 API 上跑完 6 轮配对 A/B（`stable_prefix` vs `volatile_prefix`，首轮 ~3,900 Token）：`qwen4-max` 热轮次真实 `cached_tokens` 命中率 `94.16%`（`19,968/21,206`，对比易变前缀 `0.00%`，输入账单省 `56.50%` / 总账单省 `49.09%`）；`deepseek-v4-flash` 真实命中率 `67.37%`（`15,232/22,611`，对比 `0.00%`，输入账单省 `60.63%` / 总账单省 `53.11%`）。同步在真实隔离 PG16 实测 `assessment_judge_cache`（1 次真 `qwen4-max` 判分 `20.35s` + 5 次同键重放 P50 `7.38ms`，`2,757x` 提速、`0.0%` 分数漂移、负例隔离全通过）。
- **代码**：`server/app/ai/llm/dialect.py`；`server/app/domains/assessment/grading/cache.py`；`server/acceptance/e4_prefix_ttft_bench.py`；`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`。
- **为什么是问题**：将假 Transport 伪造的 `85.69%` 缓存命中率写进 Benchmark 与面试讲义属于严重口径水分，面试官追问上游计费账单与真实命中回执会立即露馅。
- **目标方案**：坚守「CI 离线 Mock 仅作功能回归，严禁写入 Benchmark 报告」红线；在真实支持 Prefix Cache 的上游模型 API（如 DeepSeek Context Caching / OpenAI / Anthropic）上跑配对 A/B，落盘真实 `cached_tokens` 命中率、账单节省比例与确定性批改缓存零漂移回执。

---

## D. LLM 输出质量与评估体系

### D1. 评分 Judge 无 Meta-Evaluation：从未与人工标注基准对齐 `P0` `DONE`
- **现状**：现有评分测试只校验 Schema、引用存在性与算分公式，从未测过"LLM 打的 0–4 档与人类面试官打分的一致率"；所有评分结果固定打标 `confidence_status: 'UNCALIBRATED'`（`server/app/ai/eval/rubric_contract.py:254`）；`judge-prompt-v3 → v4` 升级无分差回归报告。
- **代码**：`server/app/ai/eval/rubric_contract.py:254`；`server/app/ai/eval/rubric_judge.py:145-146`；`server/tests/test_core_scoring.py`。
- **为什么是问题**：LLM-as-a-Judge 是你项目的核心引擎，也是 Agent 评测岗必考题。没有人工对齐集（Golden Set），面试官一句"你怎么证明你的 Judge 没有长度偏见（偏爱长废话）、位置偏见或松紧漂移？"就会把你问倒。
- **目标方案**：构建 30–50 道覆盖高/中/低分、含"长篇套话零机制"对抗样本的冻结 Golden Set，人工逐 criterion 标定 0–4 档真值；编写离线对齐评测器输出逐项一致率、Weighted Cohen's $\kappa$、总分 MAE 以及长度偏见检验（同等要点下扩写废话前后分差）；每次 Judge Prompt 或模型变更强制跑对齐回归，报告落 `docs/benchmarks/`。

### D2. 聊天自由文本讲解无事后事实性抽检 `P2` `OPEN`
- **现状**：`server/app/domains/study/blocks.py` 对图表数值与项目卡片做了强代码校验，自由文本正文仅靠事前 Prompt 合同约束。
- **代码**：`server/app/domains/study/blocks.py:74-95`；`server/app/domains/study/chat/orchestrator.py:663-668`。
- **为什么是问题**：二次在线 LLM Judge 会增加延迟与双倍成本；优先靠 B1 真实源码取证 + K1 离线评测控质量，线上事后抽检降为 P2 放冻结池。
- **目标方案**：离线采样项目问答日志做 Groundedness 审计，不在热路径串联阻塞式二次评审。

### D3. 生成题目难度写死 `difficulty=3`、无实测区分度标定 `P2` `OPEN`
- **现状**：AI 生成题审核入库固定 `difficulty=3`（`server/app/domains/bank/question_review.py:92`），缺少基于大样本作答的难度/区分度反推。
- **代码**：`server/app/domains/bank/question_review.py:92`。
- **为什么是问题**：心理测量学标定依赖百人级真实作答分布，单人本地使用期无法凑够统计显著样本，冲刺期放入第 5 波冻结池。
- **目标方案**：准备好面试话术（冷启动用 Rubric 复杂度分级，规模化后用得分率分桶与高低分组区分度校准）。

### D4. Prompt 版本治理分裂：聊天/出题/播客散落各处，缺统一 Hash 登记与回归门禁 `P1` `DONE`
- **现状**：仅 Judge 与 `project_prompts` 有 `prompt_version` + `sha256` 落库；聊天 Prompt 在 `locales/*.generation.json` 无版本追踪，出题与播客硬编码在路由/服务文件内。
- **代码**：`server/app/platform/i18n/generation.py:10-13`；`server/app/ai/eval/rubric_judge.py:145-197`；`server/app/domains/project/prompts.py`；`server/app/api/v1/question_generation.py:35-87`。
- **为什么是问题**：Prompt 与 Tool Schema 是 Agent 的核心逻辑资产，改动不留版本指纹就无法归因线上指标波动（究竟是模型升级变笨了还是谁改了一行提示词）。
- **目标方案**：收拢为统一 `PromptRegistry`：所有系统提示词与工具描述计算确定性 `bundle_version + sha256`，随每次 `TraceSpan` / `AgentMetric` 落库，并与 D1 / A4 / K1 评测脚本打通版本对比。

### D5. 模型/标准切换仅有硬拒绝，影子复核文案承诺了未产品化的能力 `P1` `DONE`
- **现状（已闭环）**：PR #121（`e9c260a`）已合入 `dev`。产品化上线只读影子复评服务 `server/app/domains/assessment/grading/shadow_service.py`、`POST /exams/{id}/shadow-review`（含限流保护）、`GET /exams/{id}/shadow-reviews` 及诊断页 `web/src/components/ShadowJudgePanel.tsx`；遇到 `CONFIG_CHANGED` 或 `NON_OFFICIAL_PUBLICATION` 时可在不改写官方分数与能力快照的前提下对比分差与 Verdict 一致率。36 题 Golden Set（SHA-256 `5bd59ac4...`）基线 MAE `0.0`/一致率 `100%` 对照 `+1` 偏移 MAE `21.84`/一致率 `55.56%`，隔离库实测 `65.0 → 87.5` 且官方库不可变。
- **代码**：`server/app/domains/assessment/grading/shadow_service.py`；`server/app/api/v1/exams.py`；`web/src/components/ShadowJudgePanel.tsx`；`docs/benchmarks/d5-shadow-judge-20261203.json`；`server/tests/test_d5_shadow_judge.py`。
- **为什么是问题**：文案承诺虚假入口伤体验；同时基于 D1 Golden Set 做候选模型只读影子对比，是"多模型选型与平滑升级"极佳的工业级工程案例。
- **目标方案**：已完成并合入 `dev`。

### D6. 上下文溢出 400 直接终态失败，缺精确重拟合自愈演练 `P2` `DONE`
- **现状（已闭环）**：PR #120（`6bbca6f`）已合入 `dev`。在错误目录层（`server/app/api/error_catalog.py`）通过 `CONTEXT_LENGTH_MARKERS` 精确归因为 `LLM_CONTEXT_TOO_LONG`（禁止无意义原样盲试），并在聊天流与 ReAct 工具循环路径执行单次预算缩紧重拟合（压缩 history / excerpts 后重试），避免误判为通用 400 Bad Request。
- **代码**：`server/app/api/error_catalog.py`；`server/app/ai/memory/short_term/rolling_summary.py`；`server/app/domains/study/chat/orchestrator.py`；`server/tests/test_c2_d6_context_memory.py`。
- **为什么是问题**：多轮工具调用或罕见长文本仍可能触碰真实窗口边界，网关识别溢出错误码自动触发 C2 压缩重发一次能显著提升长会话韧性。
- **目标方案**：已完成并合入 `dev`。

### D7. 代码题无容器沙箱执行，采用诚实静态评审 `P2` `ACCEPTED`
- **现状**：`server/app/domains/project/practice.py` 只做 diff/代码静态评审与行号引用核查，显式声明未执行代码并拦截"测试已跑通"类伪造结论。
- **代码**：`server/app/domains/project/practice.py:77,89,236,256-259`。ADR 见 `docs/adr/0007`。
- **为什么是问题**：本地桌面优先形态下强塞 Docker/gVisor 不可信代码沙箱运维极重且偏离核心面试题型，当前诚实披露边界完全站得住脚。
- **目标方案**：维持 `ACCEPTED`；面试被问到代码执行沙箱时，清晰回答隔离方案（一次性无网容器 + seccomp/rlimit + rootfs 只读 + PID/输出截断）及本项目不做本地执行的安全边界考量。

### D8. 图片已有视觉提取，口述保留分回合交互 `P2` `ACCEPTED`
- **现状**：图片输入有类型和尺寸检查，视觉模型可以提取题目。聊天与考试共用服务端口述回合。
- **代码**：`server/app/domains/study/import_extract.py`、`server/app/api/v1/voice_mock.py`、`docs/adr/0021-voice-practice-turns.md`。
- **为什么是问题**：兼容文本接口不保证可读图，转写和朗读也需要各自可用。分回合语音练习不能证明全双工实时交互。
- **目标方案**：核验图片失败、无转写能力时的文字输入以及刷新后的服务端题序。

### D9. 评分原文引用规范化匹配、跨句省略号定位与单字虚词防绕过 `P0` `DONE`
- **现状（已闭环）**：PR #76（`31a7bd9`）已升级 `server/app/ai/eval/rubric_contract.py` 的 `match_answer_quote` 与 `_quotes`：支持 NFKC/空白/全半角标点归一化匹配、`...`/`…` 跨句顺序分段校验、精确与归一化 `[start, end)` 原文切片反查，并强制执行实质字符长度下限与单字/虚词黑名单拦截（含 `critical_errors` 引用切片，111 项测试通过）。
- **代码**：`server/app/ai/eval/rubric_contract.py`；`server/tests/test_assessment_rubric.py`。
- **为什么是问题**：已堵死单字 `"的"` 与跨句单字拼接绕过漏洞，同时消除合法折行摘录误判。
- **目标方案**：已完成并合入 `dev`。

---

## E. 成本与性能治理

### E1. 聊天生成准入无全局与工作区并发闸 `P0` `DONE`
- **现状（四轮确认）**：PR #51（`6c6e080`）已合入。`study_chat_capacity.admit_generation` 使用 `pg_advisory_xact_lock` 实现工作区与全局并发准入控制，超限返回 `429 + Retry-After`，配合进程内 `Semaphore` 双重兜底（注：将聊天后台任务彻底迁入跨进程持久队列归入 `F1/F4` 统一收口，不重复记账）。
- **代码**：`server/app/domains/study/chat/capacity.py`；`server/app/domains/study/chat/orchestrator.py`。
- **为什么是问题**：已堵住并发刷爆模型账单漏洞。
- **目标方案**：保持准入闸契约；进程重启不丢在飞流式任务由第 4 波 `F1/F4` 收口。

### E2. 保留两阶段调用记录，金额限额未启用 `P0` `ACCEPTED`
- **现状**：历史实现见 PR #54 和 #60。提交 `bd882c2` 调整为只计用量。当前 reserve 写入 token_only，金额为零。settle 记录用量，无法判定时保留 UNKNOWN。站点金额熔断固定返回未触发。
- **代码**：`server/app/ai/llm/billing/ledger.py`、`server/app/platform/runtime/spend_fuse.py`、`server/app/platform/runtime/profile.py`。
- **为什么是问题**：零金额字段无法证明供应商没有扣款，也不能承诺历史方案中的日额度生效。
- **目标方案**：付费运行应独立控制预算，按供应商回执核算。恢复金额约束前需重新核验价格、并发预留、未知结算和跨日边界。

### E3. API 层缺按工作空间分级限流 `P1` `DONE`
- **现状（四轮确认）**：PR #55（`9cfb2cd`）已合入。`ApiRateLimitMiddleware` 按读/写/付费模型触发分级限流并返回标准 `429 + Retry-After`。
- **代码**：`server/app/api/rate_limits.py`；`server/app/platform/runtime/rate_limits.py`。
- **为什么是问题**：已收敛突发流量攻击面。
- **目标方案**：保持现状。

### E4. 首字延迟（TTFT）优化缺连接池复用、并行取证与前缀缓存组合拳及配对 A/B 实证 `P1` `DONE`
- **现状（已闭环）**：PR #119（`d8adcbd`）已合入 `dev`（配合 B7 连接池与 C3 前缀缓存形成 TTFT 组合闭环）。`study_chat._gather_sources` 通过 `_readonly_gather_session` 派生独立只读 `AsyncSession` 并行执行 `memory` / `project` / `jd` 三路取证，`hybrid_rag.sync_workspace_library_chunks` 采用单条 PG `hashtext` 聚合指纹 + `_SYNC_FINGERPRINT_CACHE` 跳过未变更全表扫描。配对 A/B 实测：并发取证 p50 从 `349.87ms` 降至 `187.38ms`（`1.87x`），Hybrid RAG 同步从 `61.72ms` 降至 `22.87ms`（`2.70x`）。
- **代码**：`server/app/domains/study/chat/orchestrator.py`；`server/app/ai/rag/pipeline.py`；`server/acceptance/e4_prefix_ttft_bench.py`；`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`。
- **为什么是问题**：把 42s 长上下文项目问答首字压下来并给出严谨的阶段拆解（检索耗时 vs 建连耗时 vs Prefill 耗时）与 p50/p95 配对实验数据，是极强的性能优化谈资。
- **目标方案**：已完成并合入 `dev`。

### E5. 运维看板拉最近 5000 条明细进内存算分位数 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：将 `server/app/api/v1/ops_metrics.py:_agent_block` 的 5,000 行 ORM 内存拉取彻底下推至 PostgreSQL 原生聚合查询 `server/app/api/v1/ops_agent_agg.py`——采用 `percentile_disc(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY COALESCE(duration_ms, 0))` 与流式 TTFT `FILTER (WHERE stream IS TRUE AND ttft_ms IS NOT NULL)` 保持与 `agent_metrics.percentile` 完全一致的离散最近秩语义，并将 `errors` / `finish_reasons` / `by_model`（含 `mode()` 主传输通道）/ `by_transport` / `by_prompt_version` / `by_release_sha` 全部在 PG 侧分组聚合，Python 侧内存恒定 $O(1)$ 且消除 5,000 行截断失真（`truncated=False`）。保留 `_agent_query` 供 `ops_recent` 明细下钻使用，隔离 PG 实测覆盖 5,120 行规模验证与 `summarize_agent` 逐字段对齐。
- **代码**：`server/app/api/v1/ops_agent_agg.py`；`server/app/api/v1/ops_metrics.py`；`server/tests/test_e5_ops_pg_percentile.py`；`server/tests/test_ops.py`。
- **为什么是问题**：在 2vCPU/2GB 单机 ECS 上将数千条 ORM 实体拉入 Python 计算分位数存在内存抖动与 5,000 条截断偏差，下推 PG 原生聚合彻底消除 OOM 风险。
- **目标方案**：已完成并合入 `dev`。

### E6. 真千块级数据库负载下并行取证与纯只读检索端到端 TTFT 配对实测（补实 `E4`） `P1` `DONE`
- **现状（已闭环）**：旧含 `asyncio.sleep` 合成报告已归档至 `docs/benchmarks/archive_v1_synthetic/`，新建零 `sleep`/零 `synthetic_transport` 的 `server/acceptance/e6_ttft_live_bench.py` 在真实隔离 PG16 灌入 215 篇文档 / `2,083` 个 512d HNSW 子块 / `1,085` 父块 / `40` 条 A10 HNSW 记忆与真实项目代码，跑完 6 轮 AB/BA 配对实测 + 真实 `deepseek-v4-flash` 流式首字：并发只读 `asyncio.gather` 将 `project_ms (15.29ms)` 与 `memory_ms (25.75ms)` 完全隐藏在 `knowledge_ms (2386.93ms)` 内（额外开销仅 `0.07ms`，`gather` P50 `2592.30ms → 2387.00ms` `1.09x` 且 0 写库；端到端 TTFT P50 `3481.68ms → 3260.01ms`，`-221.67ms`），并如实定位 2 千块下真正瓶颈为本地 CPU ONNX Cross-Encoder（`~2.4s`）与公网 LLM 首字（`~0.75–0.93s`）。
- **代码**：`server/app/domains/study/chat/orchestrator.py`；`server/acceptance/e4_prefix_ttft_bench.py`；`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`。
- **为什么是问题**：用 `asyncio.sleep` 编造 `1.87x` 提速数字与全表 TOAST 扫描的假快路径，既不能反映真实 PG 并发负载下的尾延迟表现，也是面试官一眼识破的造假红线。
- **目标方案**：在真实 PostgreSQL 千块级知识库负载（`A11` 语料 + 真实项目仓库 + 真实记忆表）与真实上游模型 API 上，对读写解耦前后、串行 vs 并发取证跑配对 A/B，诚实落盘无 `sleep` 掺水的端到端 TTFT P50/P95 分阶段拆解报告。

---

## F. 可靠性与任务基建

### F1. 评分 Outbox 依赖单机本地文件，容器重建或多实例下防重付费失效 `P1` `DONE`
- **现状（已闭环）**：PR #118（`903725e`）已合入 `dev`。新增共享 PostgreSQL `assessment_step_outbox` 表，以 `(step_id, input_hash)` 唯一约束、`fencing_token`、`result_sha256` 完整性校验及 ACK 门控 TTL 清理替代单机文件缓存。跨进程 `kill -9` 故障注入实测：节点 A 落盘后强杀，节点 B `8397.02ms` 完成接管，全程 `total_paid_llm_calls=1`（`zero_double_pay_verified=true`）。
- **代码**：`server/migrations/20261203_f1_assessment_step_outbox.sql`；`server/app/models/assessment.py`；`server/app/domains/assessment/worker/executor.py`；`docs/benchmarks/f1-f4-outbox-drain-20261203.json`；`server/tests/test_f1_pg_outbox.py`。
- **为什么是问题**：你的持久队列（租约 + fencing + 幂等重放）是全项目最硬核的分布式工程亮点，但本地文件 Outbox 留下了"单机耦合"破绽，面试官追问容器无状态扩缩容时会卡壳。
- **目标方案**：已完成并合入 `dev`。

### F2. 三套后台任务队列统一 `FOR UPDATE SKIP LOCKED` 抽象、可配置并发上限与多 Worker 竞争消费验证 `P2` `DONE`
- **现状（已闭环，2026-12-20）**：在 `server/app/platform/runtime/job_queue.py` 抽取统一任务队列与租约围栏原语（`PoolSlotSpec`、`ConcurrencyPolicy`、`acquire_claim_admission`、`skip_locked_candidates`、`claimable_step_predicate`、`grant_fenced_lease` / `renew_fenced_lease` / `release_fenced_lease` / `revoke_fenced_lease`），统一改造评分（`assessment/jobs.py`）、项目分析（`project/jobs.py`）与播客（`podcast/jobs.py`）三条队列：① 认领查询全部走 PostgreSQL `FOR UPDATE [OF ...] SKIP LOCKED` 消除锁等待与重复认领；② 用亚毫秒级事务内准入检查替代长持有全局锁，在 `server/app/config.py` 提供可配置 `WORKER_MAX_CONCURRENCY`（2C2G 默认 `1`，可水平扩至 `N > 1`）与 `WORKER_WORKSPACE_MAX_CONCURRENCY`（按租户隔离嘈杂邻居），心跳/完成/失败/模型 RPC 全程不持准入锁；③ 配套 `server/migrations/20261220_pg18_hot_query_composite_indexes.sql` 的 `O(active)` 部分队列索引（`ix_assessment_scoring_steps_queue` `32 kB`、`ix_project_analysis_steps_queue` `16 kB`、`ix_project_analysis_steps_ws_active_lease` `16 kB`），将 Worker 轮询活跃计数从 `Seq Scan`（`190` 块 / `0.305ms`）压至 `Index Only Scan`（`2` 块 / `0.008ms`，`38.1x`）；④ 在隔离 PG18.6 上通过 `server/tests/test_f2_skip_locked_workers.py` 7/7 并发验证（4 并发评分/项目/播客 Worker 零重复精确一次、全局/工作区并发上限实测、过期租约与旧 `fencing_token` 崩溃恢复围栏）及 127/127 存量 Worker/Job 回归全绿。
- **代码**：`server/app/platform/runtime/job_queue.py`；`server/app/config.py`；`server/app/domains/assessment/jobs.py`；`server/app/domains/project/jobs.py`；`server/app/domains/podcast/jobs.py`；`server/migrations/20261220_pg18_hot_query_composite_indexes.sql`；`docs/adr/0025-unified-skip-locked-job-queue.md`（取代 `docs/adr/0001-global-single-worker-concurrency.md`）；`server/tests/test_f2_skip_locked_workers.py`。
- **为什么是问题**：已闭环；单机默认 `1` 并发控成本与多 Worker 水平扩展均通过同一套 `SKIP LOCKED + fencing_token` 底座原生支持。
- **目标方案**：已完成，保持 `ADR-0025` 契约与 PG18 并发竞争回归门禁不变。

### F3. 零豁免全量 CI 门禁与跨平台隔离测试闭环 `P0` `DONE`
- **现状（已闭环）**：PR #50（`4cbb877`）已合入 `dev` 并全绿通过 GitHub Actions 四个门禁作业（`backend` 在 `ubuntu-24.04` 零 `--ignore` 全量跑通 2,002 项隔离测试、`frontend` 单测/类型检查/构建、`lint-baseline` 统计摘要、`gate-contract` 11 项安全与 PG16/`age v1.3.2` 契约自检），同时将 `server/tests/study_chat_crash_probe.py` 对齐第 1 波 G6/H1/H2/E2 安全与计费闸门。
- **代码**：`.github/workflows/ci.yml`；`.github/workflows/nightly-crash-probe.yml`；`.github/workflows/tests/test_ci_gate.py`。
- **为什么是问题**：零豁免全绿 CI 门禁已立住。
- **目标方案**：已完成并合入 `dev`。

### F4. 停机与重启硬杀在飞任务，缺优雅排空（Graceful Drain）与租约主动释放 `P1` `DONE`
- **现状（已闭环）**：PR #124（`836a908`）已合入 `dev`。在 `entrypoints/workers/project_worker/`、`server/app/domains/assessment/jobs.py`、`server/app/domains/project/jobs.py`、`server/app/main.py` lifespan、`server/app/api/v1/bank.py`、`domains/study/chat/` 与 `deploy/personal-processes.ps1` 实现 Worker `SIGINT`/`SIGTERM`/Windows `--stop-file` 优雅排水、Pre-RPC 无损退回 `QUEUED`、`OUTCOME_UNKNOWN` 快速主动释租（实测 `492.35ms` 释租 vs `45s/180s` TTL，短任务 `934.82ms` 零丢失完结）及 `asyncio.gather` 并发 lifespan 收口（`30s + 5s <= 35s` Docker 宽限）。
- **代码**：`server/app/entrypoints/workers/project_worker/loop.py`；`server/app/main.py`；`server/app/api/v1/bank.py`；`deploy/personal-processes.ps1`；`docs/benchmarks/f1-f4-outbox-drain-20261203.json`；`server/tests/test_f4_graceful_drain.py`。
- **为什么是问题**：工业级后台服务要求滚动发布时零误杀、快速交接（停止认领新任务 → 等待短任务完成或主动回退租约 → 安全退出）。
- **目标方案**：已完成并合入 `dev`。

### F5. SQL 迁移已按文件与摘要登记 `P2` `DONE`
- **现状**：迁移器在 PostgreSQL 咨询锁内识别待执行文件，每份 SQL 在独立事务内执行并将文件名、SHA-256 和时间写入 schema_migrations。
- **代码**：`server/migrate.py`、`server/tests/test_w2_concurrency_startup_and_migrations.py`。
- **为什么是问题**：ORM 建表与版本化 SQL 的职责不同，启动成功不能证明升级脚本完整。
- **目标方案**：覆盖空库、重复启动、并发迁移、文件漂移和失败续跑。

### F6. 备份加密与隔离恢复守卫 `P2` `DONE`
- **现状（四轮确认）**：PR #57（`083ace7`）+ PR #64（`a5c7601`）已合入。实现加密备份、隔离恢复验证以及 `recovery_control` 恢复态守卫。
- **代码**：`deploy/backup.ps1`、`deploy/restore.ps1`；`server/app/platform/runtime/recovery_control.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持现状。

### F7. 全局安全异常边界与统一错误信封 `P1` `DONE`
- **现状（四轮改判）**：**PR #69（`01f1462`）已合入 `origin/dev`**。新增 `server/app/api/errors.py`（`ErrorBoundary`、`RequestCorrelation`、`install_error_handlers`），未捕获异常、HTTP 错误与 422 校验错误统一返回含 `code / message / request_id` 的安全 JSON 信封并统计错误计数，不再泄露内部堆栈。
- **代码**：`server/app/api/errors.py`；`server/app/main.py:84-108`。
- **为什么是问题**：API 错误契约与关联 ID 出口已收口。
- **目标方案**：与 G1 Worker 侧日志关联 ID 打通即可。

### F8. 观测路径静默吞错告警、确认租约续期与评分结果回执 `P1` `DONE`
- **现状（已闭环）**：PR #70（`702f9ec`）已合入 `dev`。补齐进程级有界失败信号 `server/app/platform/runtime/failure_signals.py`、`project_worker` / `assessment_worker` / `study_notes` 确认租约围栏与评分原件精确 ACK 回执清理。
- **代码**：`server/app/platform/runtime/failure_signals.py`；`server/app/entrypoints/workers/project_worker/loop.py`；`server/app/domains/assessment/worker/executor.py`；`server/app/domains/study/notes.py`。
- **为什么是问题**：已加固分布式租约围栏与失败可观测性。
- **目标方案**：已完成并合入 `dev`（持久表级 Outbox 演进归入 `F1`）。

---

## G. 可观测性与运维

### G1. 结构化 JSON 日志、按大小轮转与跨进程 `correlation_id` 全链路贯穿 `P0` `DONE`
- **现状（已闭环）**：PR #52（`95bb961`）与 PR #50 已合入 `dev`。`server/app/ai/telemetry/http_middleware.py` 统一 `RequestContextMiddleware`（默认遵循 E3/F7 服务端自生成反反射契约，支持受信网关开关）、`structlog` `stderr` JSON 渲染与 `RotatingFileHandler` 轮转，并打通 HTTP `X-Request-ID` → `study_chat` / `assessment_worker` / `project_worker` JSON 日志 → PostgreSQL `AgentMetric.correlation_id` 三端贯通。
- **代码**：`server/app/ai/telemetry/http_middleware.py`；`server/migrations/027_metric_correlation.sql`；`server/tests/test_observability.py`。
- **为什么是问题**：跨异步与后台 Worker 的请求级追踪已打通。
- **目标方案**：已完成并合入 `dev`。

### G2. 缺标准 `/metrics` 指标暴露（HTTP / 队列积压 / LLM 调用维度） `P1` `DONE`
- **现状（已闭环）**：PR #123（`dc5e5ce`）已合入 `dev`。通过 `prometheus-client` 独立注册表、个人/公开双端 `GET /metrics`（`Depends(require_local_owner)`、`Cache-Control: no-store`）与 `server/app/ai/telemetry/metrics.py` 暴露 HTTP QPS/延迟直方图、LLM 调用/Token/缓存节省额及三条 PG 队列积压深度/最老等待年龄，配合 `404 -> /__unmatched__`、`/{id}` 归一化、`SET LOCAL lock_timeout = '1s'` 与 `Dockerfile.seed.dockerignore` 允许清单。
- **代码**：`server/app/api/metrics.py`；`server/app/ai/telemetry/metrics.py`；`server/Dockerfile.seed.dockerignore`；`server/tests/test_g2_prometheus_metrics.py`。
- **为什么是问题**：与 K3 配合构成完整的可观测性底座，避免纯手工查库。
- **目标方案**：已完成并合入 `dev`。

### G3. 五路阈值周期巡检与 SMTP 持久化监控告警 `P1` `DONE`
- **现状（已闭环）**：PR #71（`1bf82a0`）已合入 `dev`。`server/app/entrypoints/workers/alert_worker.py` 与 `server/app/ai/telemetry/alerts/observers.py` 实现 Worker 心跳、队列积压、日成本、错误率与加密备份新鲜度五路证据周期巡检与持久化通知（`UNKNOWN` 不误判恢复，SMTP 不确定状态不盲目重发）。
- **代码**：`server/app/entrypoints/workers/alert_worker.py`；`server/app/ai/telemetry/alerts/incidents.py`；`server/app/ai/telemetry/alerts/observers.py`。
- **为什么是问题**：已具备主动阈值巡检与告警闭环。
- **目标方案**：已完成并合入 `dev`。

### G4. 进程存活（Liveness）与数据库就绪（Readiness）探针拆分 `P2` `DONE`
- **现状（四轮改判）**：**PR #68（`4bd8d41`）已合入 `origin/dev`**。新增 `server/app/platform/runtime/readiness.py` 拆分存活检查与真实数据库就绪探针，故障时正确返回非 200 供编排层摘流。
- **代码**：`server/app/platform/runtime/readiness.py`；`server/app/main.py`。
- **为什么是问题**：已解决静态假健康探针问题。
- **目标方案**：保持现状。

### G5. 后台模型密钥与仓库凭据信封加密存储 `P1` `DONE`
- **现状（四轮确认）**：PR #56（`a2d3eb3`）已合入。`server/app/platform/auth/secret_storage.py` 实现绑定上下文的 AES-GCM 加密与存量平滑迁移。
- **代码**：`server/app/platform/auth/secret_storage.py`。
- **为什么是问题**：已消除明文凭据落库风险。
- **目标方案**：保持现状。

### G6. 个人版启动弱口令拦截与首启安全令牌 `P2` `DONE`
- **现状（四轮确认）**：PR #58（`5a2d633`）已合入。`server/app/entrypoints/personal_startup.py` 启动预检拒绝默认开发口令。
- **代码**：`server/app/entrypoints/personal_startup.py`；`server/app/config.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持现状。

### G7. 观测表无限增长无归档分区，数据导出未全表覆盖 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：① 新增 `server/app/platform/db/observability_retention.py` 与 CLI 入口 `server/scripts/prune_observability.py`，支持默认 90 天（`OBSERVABILITY_RETENTION_DAYS` / `--days`）、主键分批提交（`1..5000`）、`--dry-run` 预估、幂等重跑，并在删除 `traces` 批次前先分批清理 `trace_spans` 且置空 `decision_records.trace_id`（避免 FK 冲突与全表长锁）；② 扩展 `GET /api/v1/settings/export`（`server/app/api/v1/settings_overview.py`）纳入受限 `study_sessions`（200）、`study_messages`（2000，仅用户可见字段，剥离 `coach` 内部诊断）、`projects`（200，附最新 `ProjectCard` / 有效分析摘要）与 `export_bounds`，保持 `T1-06` 双角色隔离（普通账号不含 `traces`/`trace_spans`/`decisions`）。
- **代码**：`server/app/platform/db/observability_retention.py`；`server/scripts/prune_observability.py`；`server/app/api/v1/settings_overview.py`；`server/tests/test_p2_g7_g8_g9_hardening.py`。
- **为什么是问题**：已闭环。
- **目标方案**：按需在生产计划任务中定期执行 `python server/scripts/prune_observability.py --days 90`。

### G8. 运维页已识别空密钥，仍需区别配置完整性和连通性 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：在 `server/app/ai/llm/adapter/config_store.py` 落地三态健康分类器 `inspect_llm_health` 与零明文指纹缓存/持久化记录 `record_llm_connectivity_result`：明确区分 `unconfigured`（缺密钥/空模型名/非法出站 URL）、`declared_only`（本地零出网静态校验完整但未主动测通）与 `connectivity_verified`（仅当所有者主动调用 `/settings/llm/test` 或 `/settings/workspace-llm/test` 通过并在 TTL 内有效；修改配置指纹即失效，重置即清空）。`/api/v1/ops/health` 被动健康探针零上游付费请求，并保持 `configured`/`model`/`source`/`byok_mode` 向后兼容。
- **代码**：`server/app/ai/llm/adapter/config_store.py`；`server/app/api/v1/ops.py`；`server/app/api/v1/settings_llm.py`；`server/app/api/v1/settings_workspace_llm.py`；`server/tests/test_p2_g7_g8_g9_hardening.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持被动探针零付费请求与主动测试态区分。


### G9. 项目分析API跨查询读取的一致快照尚未验证 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：已在真实隔离 PG18（`READ COMMITTED`）双连接并发测试中复现旧版两次查询混读（先读 `ProjectAnalysis=RUNNING` 后并发提交完结，再读 `AnalysisStep=SUCCEEDED` 导致 `allowed_actions=['pause','cancel']` + `coverage_status='PARTIAL'` 混合响应），并在 `server/app/api/v1/project_autopilot.py` 新增单语句原子 `LEFT OUTER JOIN` 投影 `owned_run_with_steps` 与 `latest_run_with_steps`，使 `GET /analysis-runs/{run_id}`、`POST /analysis-runs/{run_id}/{action}`、`GET /projects/{project_id}/report` 在单次 PG MVCC 快照内同时读取任务与步骤，10 轮并发提交实测零混读且下一次请求立即可见新提交。
- **代码**：`server/app/api/v1/project_autopilot.py`；`server/tests/test_p2_g7_g8_g9_hardening.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持单语句原子快照读取与现有写入保护不变。


### G10. Windows STARTTLS 回环测试挂起根因定位与夹具生命周期闭环 `P2` `DONE`
- **现状（已闭环，2026-12-20）**：精准定位根因为 Python 3.12+ `asyncio.Server.wait_closed()` 会一直等待 `_active_count == 0`，而 `Server.close()` 仅关闭监听套接字；当 `smtplib.SMTP.close()` 未发送 TLS `close_notify` 直接断开 STARTTLS/SSL 连接时，Windows IOCP 要么在 `writer.wait_closed()` 抛出 `ConnectionResetError`，要么让 `SSLProtocol` 卡在默认 30s `ssl_shutdown_timeout`（或滞留连接未 detach 导致 `_active_count > 0` 永久挂起）。在 `server/tests/test_feedback_delivery.py` 落地 `_managed_loopback_server` + `_TrackedConnection` + `_abort_connection_transports` + `_transport_wait_chain` 生命周期与等待链诊断夹具：统一登记全部 accepted transport 与 handler task、设置 `ssl_shutdown_timeout=1.0`、在优雅排空窗口后强制 abort 卡死 transport（同时覆盖 TLS 包装层与底层 raw socket 以触发 `Server._detach`），并在仍未收敛时输出结构化状态/栈链诊断；新增确定性复现用例 `test_starttls_server_shutdown_detaches_lingering_client_without_hanging`（未跳过测试、未吞业务错误、未改生产 SMTP 期限或 `UNKNOWN` 分类）。全量 `test_feedback_delivery.py` 39/39 通过，且 Windows Python 3.12.10 连续 50/50 轮 STARTTLS + SSL 压力循环零挂起全绿（总耗时 `411.27s`）。
- **代码**：`server/tests/test_feedback_delivery.py`。
- **为什么是问题**：已闭环；彻底消除 Windows Python 3.12+ 下 STARTTLS 回环测试的偶发无限挂起，并保留完整等待链排障可观测性。
- **目标方案**：保持 `_managed_loopback_server` 确定性清理与滞留客户端回归测试不变。

### G11. Prometheus `/metrics` 独立 Worker 进程跨进程 LLM 指标聚合与权限收口（补齐 `G2` 盲区） `P1` `DONE`
- **现状（已闭环）**：在 `server/app/ai/telemetry/metrics.py` 落地兼顾 Windows 本地与无状态容器的共享 PostgreSQL 跨进程聚合器，新增 `WORKER_LLM_DURATION_MS_SUM`、`WORKER_LLM_TTFT_MS_SUM`、`WORKER_LLM_TTFT_COUNT` 等 7 项 `careerpilot_worker_llm_*` 指标并在 Worker rollup 启用时保证 Web 计数零重复；`server/app/entrypoints/workers/project_worker/loop.py` 在每类任务后/周期/停机均实时 flush；`/metrics` 升级 `require_developer_or_owner` + `Cache-Control: no-store`。真实双 OS 进程实测（`worker_pid != api_pid`，隔离 PG16，`docs/benchmarks/g11-multiprocess-metrics-20261207.json`）：7 项 `careerpilot_worker_llm_*` 全部非零、`zero_web_llm_double_count: true`，8 态鉴权/吊销矩阵（匿名 401、普通用户 403、Owner/Dev 200、吊销令牌 403 `DEV_TOKEN_REVOKED` / 吊销 Cookie 401）全绿。
- **代码**：`server/app/ai/telemetry/metrics.py`；`server/app/api/deps.py`；`server/app/api/metrics.py`；`server/app/entrypoints/workers/project_worker/loop.py`；`server/acceptance/g11_multiprocess_metrics_verify.py`；`docs/benchmarks/g11-multiprocess-metrics-20261207.json`；`server/tests/test_g11_multiprocess_metrics.py`。
- **为什么是问题**：InterviewBuddy 核心重型 LLM 任务（项目分析、批改、知识库索引）大量跑在独立 Worker 进程；Web 进程单机内存注册表会造成关键成本与错误率监控完全失明。
- **目标方案**：评估对比 `PROMETHEUS_MULTIPROC_DIR` 共享目录与兼顾 Windows 本地/无状态容器的 PostgreSQL 增量聚合 Custom Collector + Web 进程实时 HTTP 直方图方案，落地跨进程指标汇总并对齐 `owner`/`developer` 权限门禁，通过真实 API + 独立 Worker 双进程联调验证非零暴露。

---

## H. 安全与输入面

### H1. 本地访问凭据过期、轮换与撤销生命周期 `P2` `DONE`
- **现状（四轮确认）**：PR #59（`7f31de5`）+ PR #62（`d931c7b`）已合入。提供带过期、轮换、撤销的本地凭据管理及容器内 CLI。
- **代码**：`server/app/platform/auth/local_credentials.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持现状。

### H2. 模型出站 URL 白名单与 DNS Rebinding 防护 `P1` `DONE`
- **现状（四轮确认）**：PR #61（`c4d9ad3`）已合入。`server/app/platform/security/outbound.py` 实现地址校验与 IP 钉死传输层，阻断内网与云元数据 SSRF。
- **代码**：`server/app/platform/security/outbound.py`。
- **为什么是问题**：已闭环（第 1 波 B7 在此安全传输层之上补进程级连接池复用即可）。
- **目标方案**：保持安全边界，在 B7 复用其 Client 实例。

### H3. 不可信面经导入防提示词注入契约与可疑指令审计标记 `P1` `DONE`
- **现状（四轮改判）**：**PR #65（`7d1de95`）已合入 `origin/dev`**。新增共享模块 `server/app/ai/harness/context/untrusted_envelope.py`（`SOURCE_AUTHORITY_CONTRACT` 权限隔离合同、`source_json` 容器分隔符转义、`source_review` 五类注入模式扫描定位标记），已接入 `server/app/api/v1/bank.py` 与 `server/app/domains/study/import_extract.py`，既防提取越权又完整保留安全题原文供人工审核。
- **代码**：`server/app/ai/harness/context/untrusted_envelope.py`；`server/app/api/v1/bank.py`；`server/app/domains/study/import_extract.py`。
- **为什么是问题**：外部文档间接注入（Indirect Prompt Injection）防护已形成统一工程范式（后续 B1 新增工具读取外部材料时直接复用 `untrusted_source` 即可）。
- **目标方案**：保持并在 B1 工具返回包装中复用该合同。

### H4. 文档解析子进程资源隔离与防压缩炸弹共享防线 `P2` `DONE`
- **现状（已扩展至多格式知识库入库管线）**：在 PR #66 受控子进程防线基础上新增 `KNOWLEDGE_POLICY`（50MB / 300 页 / 500k 字符 / 防 ZIP 炸弹）与 100% 宽松协议（MIT / Apache-2.0 / BSD，零 AGPL）结构化 Markdown 解析器 `platform/documents/markdown/`：支持 `.pdf`（`pdfplumber` 字号层级标题还原、双栏重排、GFM 表格提取 + 扫描页 `pypdfium2` 150 DPI 栅格化与 `RapidOCR` 兜底）、`.pptx`（幻灯片正文+表格+演讲者备注）、`.docx`、`.xlsx/.xls/.csv/.tsv`、`.html/.epub/.ipynb`（`MarkItDown`）及多语言源码 AST/符号切分，统一注入页码/幻灯片/工作表/行号定位锚点。
- **代码**：`server/app/platform/documents/policy.py`；`server/app/platform/documents/markdown/`；`server/app/platform/documents/runner.py`；`server/app/platform/documents/worker.py`；`server/tests/test_battle1_multiformat_parser.py`。
- **为什么是问题**：个人版与公开版解析隔离及多格式版面感知结构化入库已全面闭环。
- **目标方案**：已完成多格式扩展并合入 `dev`。

### H5. 前端缺 CSP 响应头且部分富文本依赖手写白名单清洗 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：① 后端新增纯 ASGI `SecurityHeadersMiddleware`（`server/app/api/security_headers.py`）并挂载至 `server/app/main.py` 最外层，为全站 API、错误页与 SPA 静态响应注入严格 `Content-Security-Policy`（`default-src 'self'`、`object-src 'none'`、`frame-ancestors 'none'`、`script-src` 零 `'unsafe-inline'`/`'unsafe-eval'` 并自动提取 `index.html` 主题初始化脚本的精确 SHA-256 哈希，同时兼容 SSE / Edge WSS / KaTeX / Mermaid / Pyodide WASM Worker）及 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy`、`Permissions-Policy`（放行 `microphone` 语音模拟）；② 前端将 `web/src/lib/sanitizeReviewAnswer.ts` 从手写 `<template>` DOM 遍历替换为隔离实例的 `DOMPurify 3.5.1`（保留严苛标签/类名/URL 协议白名单与无 DOM fail-closed 转义），并补充 `sanitizeMermaidSvg` 接入 `MermaidCanvas.tsx` 形成双重防线；③ 真实无头 Chromium E2E 实证全站零非预期 CSP 违规且实机拦截 `<script>`/`<img onerror>`/`<svg onload>`/`javascript:` 注入。
- **代码**：`server/app/api/security_headers.py`；`server/app/main.py`；`server/tests/test_h5_security_headers.py`；`web/src/lib/sanitizeReviewAnswer.ts`；`web/src/interview/study-pane/MermaidCanvas.tsx`；`web/tests/h5-dompurify-sanitizer.test.mjs`。
- **为什么是问题**：公网多租户部署若缺 CSP 响应头与标准化 DOMPurify 清洗，存在富文本/SVG XSS 与点击劫持敞口。
- **目标方案**：已完成并合入 `dev`。

### H6. Python 依赖未生成哈希锁文件与自动漏洞扫描 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：① 生成严格 `==` 精确锁定且保留跨平台环境标记的 `server/requirements.lock`（75 项）与 `server/requirements-dev.lock`（+9 项开发依赖），并新增一致性校验与生成工具 `server/scripts/check_dep_lock.py`（已接入 CI `static-gates` 阻断门禁）；② 在 `.github/workflows/ci.yml` 的 `lint-baseline` 非阻断作业中新增漏洞扫描步骤（`pip-audit -r server/requirements.lock --no-deps --disable-pip --progress-spinner off` 输出至 `$GITHUB_STEP_SUMMARY`），保持 5 作业发布门禁契约不变。
- **代码**：`server/requirements.lock`；`server/requirements-dev.lock`；`server/scripts/check_dep_lock.py`；`server/tests/test_h6_dep_lock.py`；`.github/workflows/ci.yml`。
- **为什么是问题**：已闭环。
- **目标方案**：更新 `requirements*.txt` 时同步执行 `python server/scripts/check_dep_lock.py --generate`。

### H7. 公开注册版缺会话滑动轮换与防枚举细节 `P2` `OPEN`
- **现状**：注册版固定周期 Cookie，缺登录审计细化。
- **代码**：`server/app/api/v1/auth.py`。
- **为什么是问题**：传统 Web 账号体系细节，与 AI Agent 岗位核心能力无关，放第 5 波冻结池。
- **目标方案**：求职冲刺期不做。

### H8. 嵌套 JSON 输入大小与深度边界守卫 `P2` `DONE`
- **现状（四轮确认）**：PR #63（`e3d2571`）已合入。`JsonInputBoundary` 中间件与显式 Pydantic 契约已覆盖全路由。
- **代码**：`server/app/api/input_boundary.py`；`server/app/platform/runtime/input_contracts.py`。
- **为什么是问题**：已闭环。
- **目标方案**：保持现状。

### H9. 账号角色分层（`standard`/`developer`）、Owner 签发开发者令牌门禁与前后端双态脱敏隔离 `P0` `DONE`
- **现状（已闭环）**：PR #135（`502163b`）已合入 `dev` 并经四层模块化重构（PR #140）与隔离 PG16 复验通过。已落地 `auth_accounts.account_tier`（`standard`/`developer`）、Owner 签发 `HMAC-SHA256` 开发者令牌（`developer_access_tokens` + `auth_sessions.developer_token_id`，吊销即返回 `403 DEV_TOKEN_REVOKED`）、Owner CLI/API 签发台、双角色注册/登录 UI 及本人 `workspace_id` 归属门禁与前后端双态脱敏隔离（`server/tests/test_battle1_schema_and_auth_tokens.py`、`web/tests/battle1-role-split-kb.test.mjs` 全绿）。
- **代码**：`server/app/models/auth.py`；`server/app/platform/auth/developer_tokens.py`；`server/app/platform/auth/sessions.py`；`server/app/api/v1/auth.py`；`server/app/scripts/dev_tokens.py`；`web/src/interview/auth/`。
- **为什么是问题**：向求职普通用户直接暴露向量维度、精排浮点数、内部状态机枚举码或底层 Span 树会破坏产品体验，而开发者调试又必须有深度透视入口；若无管理员签发令牌门禁与本人 `workspace_id` 归属校验，还存在调试接口越权风险。
- **目标方案**：账号注册即显式区分 `standard` / `developer`，`developer` 注册与登录强制核验 Owner 签发且未过期/未吊销令牌（吊销后在飞会话立即返回 `403 DEV_TOKEN_REVOKED`）；普通用户前后端双重脱敏（响应剥离 `_debug`、前端零算法黑话），开发者仅对**本人所属 `workspace_id`** 解锁深色 `Developer Lens`（严禁跨租户越权），作为战役 1–4 统一权限基线合入 `dev`。

---

## I. 工程化与交付

### I1. 重写核心架构文档并清理空壳工作流与遗留死代码 `P1` `DONE`
- **现状（已闭环）**：本分支（PR #78）已重写 `ARCHITECTURE.md`（如实反映双入口应用、LIFO 中间件链、统一 `app.project_worker` 与 `alert_worker` 拓扑、Judge-v2 + D9 引用切片与安全账本底座），下线前后端 5 个空壳工作流（仅保留 `mock` 并做旧会话读取侧安全降级），删除 `server/app/api/v1/exams.py` 死代码 `_score_questions` / `_failed_summary`，并同步 73 项看板。
- **代码**：`ARCHITECTURE.md`；`server/app/domains/study/interview_workflow.py`；`server/app/api/v1/exams.py`；`web/src/interview/chat/`。
- **为什么是问题**：文档与代码架构、界面展示已完全对齐。
- **目标方案**：随 PR #78 合入 `dev`。

### I2. 建立编号化架构决策记录（ADR 0001–0012）与 ACCEPTED 取舍口径 `P1` `DONE`
- **现状（已闭环）**：PR #53（`db2051a`）已合入 `dev`。在 `docs/adr/` 建立 `0001`–`0012` 架构决策记录与索引（覆盖全局单并发锁、fail-closed 评分、无厂商 SDK、UTF-8 启发式预算、私有账本、出站 IP 绑定、有界解析子进程，以及 `B5/B6/D7/D8/J4` 五项 `ACCEPTED` 取舍的诚实边界与复核条件），并完整归档第 1 波 11 篇专项细则。
- **代码**：`docs/adr/README.md`；`docs/adr/0001-*.md` 至 `0012-*.md`。
- **为什么是问题**：核心架构取舍已全部文档化并与代码对齐。
- **目标方案**：已完成并合入 `dev`（后续随 `C7`/`C1` 落地同步更新 `0012`/`0004` 状态）。

### I3. 前端组件测试以静态渲染为主，缺关键流式交互 E2E 常驻门禁 `P2` `DONE`
- **现状（已闭环，2026-12-19）**：新增基于 `playwright-core` 的真实无头 Chromium 流式交互 E2E 常驻脚本 `web/tests/e2e/chat-streaming.e2e.mjs`（接入 `web/package.json` `npm run test:e2e`，附跨平台 Chromium 自动发现模块 `web/tests/e2e/chromium.mjs`），以构建后的 `web/dist` + 真实 H5 CSP 响应头 + 本地状态化 SSE 回路服务器驱动真实浏览器点击流：覆盖会话建立 → 真实输入框发送 → 实机观测分片 SSE 渐进渲染 → 实时 `ProcessTimeline` 工具调用态卡片与 HITL `PolicyDecisionCard` 渲染 → `page.reload()` 历史与卡片持久恢复 → `/library/questions` DOMPurify 防 XSS 实证 → 零 `pageerror`/`console.error`/非预期 CSP 违规。同步完成 `ChatWorkspace.tsx` 零 UI 变动结构抽离（`4,438L → 2,307L`，拆出 8 个内聚 hooks/辅助模块）。
- **代码**：`web/tests/e2e/chat-streaming.e2e.mjs`；`web/tests/e2e/chromium.mjs`；`web/package.json`；`web/src/interview/chat/ChatWorkspace.tsx`。
- **为什么是问题**：仅靠 React 静态渲染单测无法捕获真实浏览器下的流式分片状态竞争、刷新恢复与 CSP 兼容性回归。
- **目标方案**：已完成并合入 `dev`。

### I4. 公开页面分流与完整应用装配已收敛 `P2` `DONE`
- **现状**：完整 API 使用统一 ASGI 入口。公开主页与文档由浏览器路由分流，工作区由登录组件隔离。
- **代码**：`server/app/main.py`、`web/src/App.tsx`、`web/src/interview/InterviewWorkspace.tsx`、`server/app/platform/runtime/profile.py`。
- **为什么是问题**：旧版双入口说明会把静态页面可访问误判为设备链路或学习服务可用。
- **目标方案**：分别检验公开匿名入口、受保护工作区、健康探针和设备实际回执。

### I5. 全套讲义（`tutorials/*.html` / `reports/`）与 `KNOWN_ISSUES.md` 诚实口径重修 `P0` `DONE`
- **现状（已闭环）**：已将全部 5 份旧 v1 合成/自测报告（`docs/benchmarks/archive_v1_synthetic/rag-a1-ablation-20261202.json`、`docs/benchmarks/archive_v1_synthetic/routing-b2-hybrid-20261202.json`、`docs/benchmarks/archive_v1_synthetic/agent-trajectory-k1-20261202.json`、`docs/benchmarks/archive_v1_synthetic/c2-long-context-retention-20261203.json`、`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`）归档至 `docs/benchmarks/archive_v1_synthetic/` 并附 `README.md`；全面重修仓库内 `scripts/wave3_tutorials/`、`scripts/wave4_tutorials/` 及 `KNOWN_ISSUES.md` 面试红线与里程碑，彻底清零把 `ts_rank_cd` 称 BM25、把 9 权重公式称 Cross-Encoder、把 `selftest 1.0000` 和人工 `sleep` 合成数冒充真模型实测的话术，全部指标 1:1 锚定第 5–8 波真模型/真语料实测回执（本地离线讲义库同步重建 65 篇）。
- **代码**：`KNOWN_ISSUES.md`；`scripts/wave3_tutorials/`；`scripts/wave4_tutorials/`；`docs/benchmarks/archive_v1_synthetic/README.md`。
- **为什么是问题**：面试官一旦对照讲义与源码/基准 JSON 逐行核对，任何夸大或合成数字都会立刻摧毁整套第一梯队底座（`C7/B7/B8/F1/F4/D1`）的可信度。
- **目标方案**：待第 5–8 波全部工业级改造合入 `dev` 且真模型/真语料基准回执落盘后，逐篇诚实重修全套离线讲义与看板红线，归档或下线旧合成基准报告，确保每一句技术表述与数字 100% 与最新源码及实测回执一一对应。

---

## J. 产品与测量有效性

### J1. 能力画像采用保守启发式均值，缺大样本重测信度与外部面试效度研究 `P2` `OPEN`
- **现状**：`server/app/domains/assessment/competency.py` 要求至少 3 次独立观测才摆脱 `UNKNOWN`，置信度封顶 0.7，诚实标注 `observation-v2-heuristic` 未经心理测量学校准。
- **代码**：`server/app/domains/assessment/competency.py:15,124-148`。
- **为什么是问题**：真实面试通过率效度验证需要数月跨度与大量外部用户样本，求职冲刺期无法靠写代码闭门造出真实人群数据；工程侧先把 D1（单题评分准不准）做扎实即可，本项放冻结池并坦诚阐述统计前提。
- **目标方案**：保持 `UNKNOWN ≠ 0` 与未校准诚实披露，不伪造统计校准结论。

### J2. 复测调度固定 1/3/7 天，未引入自适应记忆曲线（SM-2/FSRS） `P2` `OPEN`
- **现状**：`server/app/domains/learning/loop.py:30-36` 固定间隔生成复测计划。
- **代码**：`server/app/domains/learning/loop.py:30-36`。
- **为什么是问题**：教育产品锦上添花算法，对上海通用 AI Agent 岗面试权重极低，放第 5 波冻结池。
- **目标方案**：冻结池待命。

### J3. 跨题复测考点映射依赖人工审核表，未覆盖时返回 `UNMAPPED` `P2` `OPEN`
- **现状**：`server/app/domains/assessment/retest_targets.py` 强制查已审核映射表判定新题是否覆盖旧失分项。
- **代码**：`server/app/domains/assessment/retest_targets.py:70-84,196-222`。
- **为什么是问题**：宁可标 `UNMAPPED` 不谎报"已掌握"本就是亮点设计；LLM 辅助生成映射草稿属运营提效功能，放冻结池。
- **目标方案**：冻结池待命。

### J4. 通勤播客 TTS 缺少主观听感与术语读音回归评测 `P2` `ACCEPTED`
- **现状**：播客模块有双语切分与文本规则校验，无音频听感评测集。
- **代码**：`server/app/domains/podcast/content.py`；`server/app/domains/podcast/voice.py`。
- **为什么是问题**：播客属于产品趣味外围功能，与核心 Agent 竞争力无关，投入一分钟都是浪费冲刺期生命。
- **目标方案**：标 `ACCEPTED` 彻底冻结。

---

## K. Agent 原生能力（冲刺 P6+ / P7 决胜分水岭）

### K1. 无多步 Agent 轨迹评测（Trajectory Eval）：只测单步结果，无法量化规划与工具选择质量 `P0` `DONE`
- **现状（已闭环）**：PR #106（`b046e26`）已合入 `dev`。构建 SHA-256 锁定的 20 任务 7 大类黄金轨迹评测集 `server/acceptance/agent_trajectory_v1.json` 与独立临时库评测器 `server/acceptance/trajectory_eval.py`（支持禁外网 `selftest` 与真模型 `--mode live`）：`bounded_react_hitl_v2` 取得完成率与工具 Micro/Macro F1 `1.0000`（朴素基线 `0.1000`、Schema 劣化反作弊消融 `0.6500`）、错误自愈与越界拦截率 `1.0000`、数据库副作用契约 100% 吻合。
- **代码**：`server/acceptance/trajectory_eval.py`；`server/acceptance/agent_trajectory_v1.json`；`docs/benchmarks/archive_v1_synthetic/agent-trajectory-k1-20261202.json`；`server/tests/test_k1_trajectory_eval.py`。
- **为什么是问题**：已具备可复现的多步 Agent 工具规划、故障自愈与副作用门禁量化评测矩阵。
- **目标方案**：已完成并合入 `dev`。

### K2. 缺少真实业务工具的读写权限分层、幂等键与持久化人工确认（HITL）恢复 `P1` `DONE`
- **现状（已闭环）**：PR #105（`d187cec`）已合入 `dev`。强制工具注册声明 `READ_ONLY` vs `PROPOSAL_WRITE` 与 SHA-256 `idempotency_key`，落地 `propose_study_note`、`propose_memory_candidate`、`propose_practice_question` 3 个真实领域写提案工具、持久化 `ToolInvocation` 账本与 Figma `ToolProposalCard`（Node `72:134`）；批准执行采用 `Workspace -> ToolInvocation` 固定锁序 `FOR UPDATE` 幂等提交，并将 AI 生成练习题严格隔离在 `PRIVATE_LIBRARY_ORIGINS`（`PRACTICE_ONLY` / `UNCALIBRATED`）。
- **代码**：`server/app/ai/harness/tools/hitl.py`；`server/app/models/tool_invocation.py`；`web/src/interview/chat/PolicyDecisionCard.tsx`；`server/tests/test_k2_hitl_tools.py`。
- **为什么是问题**：已打通提案与执行物理分离、刷新水合恢复及并发幂等入库的完整 HITL 闭环。
- **目标方案**：已完成并合入 `dev`。

### K3. 缺 AI 原生可观测性：只有扁平日志指标，无 OpenTelemetry GenAI Span 树与轨迹回放视图 `P0` `DONE`
- **现状（已闭环）**：PR #122（`d2224cd`）已合入 `dev`。在 Figma 文件 `Hs6iSCHD6qytkFfjo9aKDJ` 先行完成设计后落地前后端全栈升级：为 `Trace` / `TraceSpan` 补充 W3C 32-hex `otel_trace_id` / 16-hex `otel_span_id` / `parent_span_id` / `span_kind` 及 OpenTelemetry `gen_ai.*` 属性，贯通多轮 `react_round_N` / `context_shrink` 与并行工具父子树构建及 `GET /observatory/traces/{id}/otlp` 导出，并在 Observatory 页面（`web/src/components/observability/GenAISpanTree.tsx`）与聊天运行记录抽屉（`web/src/interview/chat/ContextInspector.tsx`）上线交互式瀑布流 Span 树回放与 OTLP 一键导出。
- **代码**：`server/app/ai/telemetry/tracing.py`；`server/app/models/trace.py`；`server/app/api/v1/observatory.py`；`web/src/components/observability/GenAISpanTree.tsx`；`web/src/interview/chat/ContextInspector.tsx`；`server/tests/test_k3_otel_span_tree.py`。
- **为什么是问题**：面试官问"线上一个复杂任务跑了 25 秒还答错了，你怎么在 1 分钟内定位是检索召回空、工具超时、某轮推理绕圈还是上下文截断丢了关键证据？"——能够当场打开你自己的观测台/回放页展示一棵带每步输入输出摘要、缓存命中与成本分解的 **Agent Span Tree**，视觉冲击力和工程专业度远胜千言万语。
- **目标方案**：已完成并合入 `dev`。

### K4. 受限 ReAct 工具契约对齐知识库 v2 与多步轨迹真模型 `--mode live` 实测（补实 `B1`/`K1`） `P0` `DONE`
- **现状（已闭环）**：在 `server/app/ai/harness/tools/generic/search_tool.py` 注册 Tier-0 只读 `search_knowledge` 工具对接知识库 v2（强制 `workspace_id` 隔离、`include_public=False`、剥离 `_debug` 并包装 `UNTRUSTED_SOURCE_V1`），升级 `AGENT_TOOLS_VERSION="k4-v2"` 与全套提示词。新建 SHA-256 锁定 26 任务跨行业多步评测集 `server/acceptance/agent_trajectory_v2.json`（含多格式 PDF/PPTX/XLSX/DOCX/MD 检索、跨工具链、参数自愈、HITL 写审批、未绑定项目门控与跨租户隔离），在真实 `deepseek-v4-pro` + 隔离 PG16 跑通 `--mode live`：完成率 `92.31% (24/26)`、工具选择 P `0.9688` / R `1.0000` / Micro-F1 `0.9841`（Macro-F1 `0.9903`）、参数自愈 `3/3 (100%)`、HITL 拦截 `5/5 (100%)`、越权写库 `0`、跨租户泄漏 `0`、未绑项目报错 `0`，如实归因 2 例坏例（`K4-13`、`K4-26`；同步附 `deepseek-v4-flash` `73.08%` 对比）。
- **代码**：`server/app/ai/harness/loop/react.py`；`server/app/ai/harness/tools/generic/search_tool.py`；`server/acceptance/trajectory_eval.py`；`server/acceptance/agent_trajectory_v2.json`；`docs/benchmarks/agent-trajectory-k4-live-20261207.json`。
- **为什么是问题**：面试官看到多步 Agent 轨迹评测 `F1 = 1.0000` 会立刻识别出是脚本自测而非真实 LLM 能力；缺少真模型坏例归因也无法指导工具描述与防循环提示词迭代。
- **目标方案**：将 `agent_tools` 检索入口对齐战役 1 多格式知识库 v2，扩充跨行业多步任务评测集，在真实主流模型（DeepSeek / Qwen / Gemini Flash 等）跑通 `--mode live`，诚实落盘真实完成率、工具选择 P/R/F1、参数自愈率、HITL 拦截率、Token 消耗与坏例归因分析。

### K5. OTel GenAI Span 树 OTLP/HTTP 标准对齐、战役 1–3 新增节点补全与双角色权限收口（升级 `K3`） `P1` `DONE`
- **现状（已闭环）**：校准 `server/app/ai/telemetry/tracing.py` OTLP/HTTP JSON Protobuf 映射至 `k5-v2`（`resourceSpans -> scopeSpans -> spans`、纳秒字符串时间戳、`AnyValue` 包装、`ERROR`/`FAILED` → `status.code=2`、`push_trace_otlp_http`）；在 `server/app/domains/study/chat/otel_persistence.py` 与 `server/app/domains/study/chat/turn_loader.py` 补齐全部 7 类战役 1–3 子 Span（`rag.document_parse`、`rag.query_rewrite`、`rag.hybrid_retrieve`、`rag.cross_encoder_rerank`、`routing.hybrid_intent`、`workflow.semantic_signal_eval`、`memory.async_extract_nli`）；锁定所有 `/observatory*` 端点为 `require_developer_workspace` 并在前端 `web/src/interview/InterviewShell.tsx` / `web/src/interview/chat/ContextInspector.tsx` 对 `standard` 账户隐藏 `/observatory` 与 `trace` 抽屉。真实 Jaeger `jaegertracing/all-in-one:latest` OTLP/HTTP 端到端实测通过（HTTP `200` `{"partialSuccess":{}}`，查询回显 `10/10` 节点含全部 7 类子 Span + `gen_ai.chat` + `ERROR` 节点，`CHILD_OF` 与 5 类标签前缀全校验通过，见 `docs/benchmarks/k5-otlp-jaeger-20261207.json`）。
- **代码**：`server/app/ai/telemetry/tracing.py`；`server/app/domains/study/chat/otel_persistence.py`；`server/app/domains/study/chat/turn_loader.py`；`server/app/api/v1/observatory.py`；`web/src/interview/InterviewShell.tsx`；`web/src/interview/chat/ContextInspector.tsx`；`server/acceptance/k5_otlp_jaeger_verify.py`；`docs/benchmarks/k5-otlp-jaeger-20261207.json`。
- **为什么是问题**：未经过真实 OTel Collector / Jaeger 消费验证的 OTLP 导出极易出现字段映射不兼容，且缺失新 RAG 与结构化状态评估 Span 会让端到端排障链路断裂。
- **目标方案**：逐字段校准 OTLP/HTTP JSON 规范并推入真实 Jaeger / Grafana Tempo 留存截图证据；为多格式解析、Okapi BM25/HNSW/Cross-Encoder 精排、结构化状态评估与意图路由补齐父子 Span；严格收口至 `owner` 与 `developer`（仅本人 `workspace_id`）可见。

---

## 附录：面试红线（第 5–8 波全部合入实证，严守诚实边界按真回执说话）

- ✅ **"工业级多格式知识库、双角色开发者透视台与真神经 Hybrid RAG 已闭环"** —— 第 5 波（PR #135/#158，`99acab7`）彻底清零 v1 `ts_rank_cd`/256 维自指词表/9 权重伪精排（旧 72 题报告归档至 `docs/benchmarks/archive_v1_synthetic/`），落地 `H9` 双角色令牌隔离、`A8` 多格式受限子进程解析 + Small-to-Big 异步租约索引（含独立 `project_worker` 排空）、`A9` 精确 Okapi BM25 ∥ 512d ONNX HNSW (`hnsw.iterative_scan`) + 真 Cross-Encoder 精排、`A10` 记忆向量 PG HNSW 下推与 `A11` 160 篇 / 1,030 父块 / 2,028 子块零泄题 Blind Test（`docs/benchmarks/rag-a1-industrial-v2-20261203.json`：Recall@5 `0.8780`、多轮追问 Recall@12 `0.9167`、超纲空引精确率 `1.0000`、跨租户泄漏 `0`）。
- ✅ **"自适应条件面试、语义 NLI 记忆治理与长对话约束已去正则伪智能并经真 LLM 实测"** —— 第 6 波（PR #161，`a4b023b`）全量删除后端黑话正则与固定句式规则：`B9` 受限结构化语义信号驱动纯确定性状态机，在 28 例跨行业+对抗否定盲测中准确率 `96.43% (27/28)` 对比旧基线 `46.43%`（对抗否定 `5/5` 零误推进，诚实披露唯一边界错例 `fin_02_mech_only`，见 `docs/benchmarks/b9-workflow-signals-20261207.json`）；`C8` 异步结构化提取 + 512d PG HNSW + 开放域 NLI 实测提取 `16/16`、HNSW Top-1 `100%`、NLI `12/12`（`docs/benchmarks/c8-memory-nli-20261207.json`）；`C9` 四行业 × 24 轮（96 轮，58 次真调用）紧缩预算约束保留 `24/24 (100%)` 对比旧方案 `4/24 (16.67%)`、更正驱逐 `4/4`、压缩比 `2.62x`、同 Epoch 前缀稳定 `64/64`（诚实披露 `RollingSummary` 3/28 确定性降级，见 `docs/benchmarks/c9-long-context-live-20261207.json`）。
- **第 7 波的历史数据与现行口径**　旧合成报告归档于 `docs/benchmarks/archive_v1_synthetic/`。[历史三组对比](docs/benchmarks/routing-b10-live-20261207.json) 中 Flash 的准确率为 102/108，Macro-F1 为 0.9487。当前 B10 以[精简凭证](docs/benchmarks/routing-b10-live-20261215.json)及本页 B10 条目为准。其余项目沿用各自历史样本。`K4` 26 题跨行业 `--mode live` 实测 `deepseek-v4-pro` 完成率 `92.31% (24/26)` / 工具 Micro-F1 `0.9841` / 参数自愈 `3/3` / HITL 拦截 `5/5` / 越权写与跨租户泄漏 `0`（诚实披露 2 例坏例 `K4-13`/`K4-26` 及 `flash` `73.08%` 对比，见 `docs/benchmarks/agent-trajectory-k4-live-20261207.json`）；`C10` 真公网 API（`synthetic_transport: false`）`qwen4-max` 缓存命中 `94.16%`（总费用 `-49.09%`）、`deepseek-v4-flash` 命中 `67.37%`（总费用 `-53.11%`），真 PG16 评分缓存 `5/5` 零漂移复现（`20,349ms → 7.38ms`，`2,757x` 加速，见 `docs/benchmarks/c10-prefix-cache-live-20261207.json`）；`E6` 零假睡 2,083 子块 PG16 + 真流式 LLM AB/BA 配对实测，并发取证把 `project (15.29ms)` 与 `memory (25.75ms)` 完整藏进 `knowledge (2386.93ms)`（仅 `0.07ms` 调度开销、0 写库、端到端 TTFT `3481.68ms → 3260.01ms`），并诚实定位本地 CPU ONNX Cross-Encoder（`~2.4s`）与上游 LLM 首字耗时（`~0.75–0.93s`）为真实瓶颈（`docs/benchmarks/e6-ttft-live-20261207.json`）。
- ✅ **"跨进程 Prometheus `/metrics` 与标准 OTLP/Jaeger 全链路追踪已实测闭环"** —— 第 8 波（`G11/K5/I5`）完成真实双 OS 进程验证（`worker_pid != api_pid`）：7 项 `careerpilot_worker_llm_*` 全部非零且 Web 零重复计数、8 态鉴权/吊销矩阵全绿（`docs/benchmarks/g11-multiprocess-metrics-20261207.json`）；OTLP/HTTP JSON `k5-v2` 实推真 Jaeger 容器返回 HTTP `200` 并收录全部 `10/10` 节点（含战役 1–3 全部 7 类子 Span + `ERROR status.code=2`），观测台与 trace 抽屉对 `standard` 用户严格隐藏（`docs/benchmarks/k5-otlp-jaeger-20261207.json`）。
- ✅ **"我的网关协议、跨机事务性 Outbox、优雅排水与安全隔离底座已达工业级"** —— 第 0–4 波第一梯队底座（`C7/B7/B8/C1` 流式 `tool_calls` 与 Strict `json_schema`、`F1/F4` 共享 PG `assessment_step_outbox` 实测 `kill -9` 跨节点接管 `8.40s` 严格 0 次重复付费与 `492.35ms` 主动释租、`H2` IP 钉死防 DNS Rebinding、`H3` 防注入契约、`H4` 受限解析子进程、`K2` 双锁幂等 HITL、`D5` 只读影子复评）均经真代码与隔离测试实证，可直接主讲。
- ✅ **"LLM 评分已完成人工基准校准与长度偏见实测"** —— 第 2 波 `D1` 已冻结 36 题（108 项 0–4 档人工标定，含 8 组 concise/verbose 长度偏见对抗对）Golden Set（SHA-256 `5bd59ac4...`），在 `deepseek-chat` 上实测 `judge-prompt-v4` 取得二次加权 Cohen's $\kappa = 0.9628$、总分 MAE $= 2.67$、关键错误 $\text{F1} = 1.000$、正向长度膨胀率 `0.0%`（相对 `v3` 校验率 `+2.78%`、MAE `-0.29`）；但需诚实说明样本规模（36 题单人标注），未人工复核的题库 Rubric 仍保持 `UNCALIBRATED`。
- ❌ **"严禁再引用已归档的旧 v1 合成/自测报告数字"** —— 凡归档于 `docs/benchmarks/archive_v1_synthetic/` 的 `0.9914`、`0.9693`、`selftest 1.0000`、`85.69%`、`187.38ms/2.70x`、`7/7` 仅作为历史架构演化对照，面试一律只报第 5–8 波真模型/真语料实测回执及诚实坏例。
- ❌ **"能力画像能预测真实面试通过率"** —— 启发式均值估计（J1），诚实讲清 `UNKNOWN ≠ 0` 与防污染边界即可，这反而是加分项。
- ❌ **"代码题在沙箱里跑单测 / 策略自动在线进化"** —— 明确作为安全与样本量权衡下的 `ACCEPTED` 取舍（D7 / B5），主动讲为什么不做比硬凑玩具实现高级得多。

## 附录：已合入第 0–4 波工业级工程基线（49 项已在 `origin/dev` @ `836a908` 落地，连同 5 项 `ACCEPTED` 共 `54/73`，切勿重复施工）

| 条目 | PR | 合入 SHA | 已落地的工业级证据 |
|---|---|---|---|
| **A2** | #37 / #67 | `7455ed1` / `2f5ec80` | 中文查询停用词长度降序清理、显式主题抽取、有界清单直出与多主题保留 |
| **A3** | #37 | `7455ed1` | 检索来源完整性五维摘要（总命中 vs 展示条数），消除"局部当全集"幻觉 |
| **E1** | #51 | `6c6e080` | 聊天生成 `pg_advisory_xact_lock` 工作区/全局并发准入闸 + 429 `Retry-After` |
| **E2** | #54 / #60 | `80ff293` / `50870a0` | 私有模型预留-结算货币账本（`asyncio.shield` 防取消漏结）+ 分模型计价 |
| **E3** | #55 | `9cfb2cd` | 按可信工作空间分级 API 速率与日配额限制中间件 |
| **F6** | #57 / #64 | `083ace7` / `a5c7601` | 加密数据库备份、隔离库恢复校验与 `recovery_control` 恢复态守卫 |
| **F7** | #69 | `d2e8286` | 纯 ASGI 全局安全异常边界、422/500 统一错误信封（含 `request_id`）与错误计数 |
| **F8** | #70 | `702f9ec` | 确认租约围栏、评分原件精确 ACK 回执清理与进程级有界失败信号 |
| **G3** | #71 | `1bf82a0` | 五路证据周期巡检与 SMTP 持久化告警（`UNKNOWN` 不误判恢复） |
| **G4** | #68 | `4bd8d41` | 进程存活（`/healthz`）与数据库真实就绪（`/readyz`）探针分离 |
| **G5** | #56 | `a2d3eb3` | 后台 API Key / GitHub Token 绑定上下文 AES-GCM 信封加密与存量迁移 |
| **G6** | #58 | `5a2d633` | 个人版启动安全预检断言（拒绝默认弱口令）与运行时登录收敛 |
| **H1** | #59 / #62 | `7f31de5` / `d931c7b` | 本地凭据哈希存储、过期时间、平滑轮换、即时撤销与容器内维护 CLI |
| **H2** | #61 | `c4d9ad3` | 模型出站 URL 白名单与解析后 IP 钉死传输层（防 SSRF 与 DNS Rebinding） |
| **H3** | #65 | `7d1de95` | `untrusted_source` 不可信外部资料权限隔离合同、分隔符转义与五类注入标记 |
| **H4** | #66 | `c7d42ee` | 个人版与公开版共享受控子进程文档解析池（防内存打爆/压缩炸弹/超页超像素） |
| **H8** | #63 | `e3d2571` | 请求体嵌套 JSON 深度/体积硬边界中间件与全路由显式 Schema 收口 |
| **F3** | #50 | `4cbb877` | GitHub Actions 全量 2,002+ 隔离测试零豁免门禁与契约防退化自检（`docs/known-issues/reports/wave01/F3.html`） |
| **G1** | #52 / #50 | `95bb961` / `4cbb877` | `structlog` `stderr` JSON 轮转日志与 HTTP → Worker → `AgentMetric` 全链路 `correlation_id`（`docs/known-issues/reports/wave01/G1.html`） |
| **I2** | #53 | `db2051a` | ADR `0001`–`0012` 架构决策体系与 `B5/B6/D7/D8/J4` 诚实取舍重评阈值（`docs/known-issues/reports/wave01/I2.html`） |
| **C6** | #77 | `03c189a` | 消除练习生成 `_format_context_notes` 混入 Python `str(notes)` 字面量污染（`docs/known-issues/reports/wave01/C6.html`） |
| **I1** | #78 | `7bee713` | 源码实证重写 `ARCHITECTURE.md`、删除 `judge-v1` 死代码与下线 5 个空壳工作流（`docs/known-issues/reports/wave01/I1.html`） |
| **D9** | #76 | `31a7bd9` | 判卷引用 NFKC/标点空白归一化、`...`/`…` 有序跨度锚定与单字/虚词绕过拦截（`docs/known-issues/reports/wave01/D9.html`） |
| **C7** | #79 | `e4dbe51` | 无状态原生多轮 `messages` 协议、冻结 `LLMCallResult` 与前缀缓存友好裁剪（`docs/known-issues/reports/wave01/C7.html`） |
| **B7** | #80 | `641d056` | 流式 `tool_calls` 增量拼装、多厂商方言层、防重绑定长连接池与异步合并刷盘（`docs/known-issues/reports/wave01/B7.html`） |
| **C1** | #81 | `333d9f7` | 零外网本地缓存 `TokenCounter`、中继模型安全裕度 `billing_ceiling` 与 `ADR-0004` 替代（`docs/known-issues/reports/wave01/C1.html`） |
| **B8** | #82 | `80b6759` | Strict `json_schema` 受限解码编译器、400 零消耗降级负缓存、字段路径级修复与 `ObservationMasker`（`docs/known-issues/reports/wave01/B8.html`） |
| **A7** | #96 | `4abe2cf` | 显式/软性标识符分层（消除未引号 CamelCase 归零并守住防编造）、checkout/snapshot 有界内容预筛与面经/笔记 PG SQL 下推+`pg_trgm` 索引（`auto_quality_v1` Recall@5 池化 `83.3%→86.1%`，资料库 p50 延迟 `-1.03ms`） |
| **A4** | #97 | `389905c` | 72 题四分层冻结资料库检索评测集（SHA-256 `a159bb5a...`）与禁外网离线评测器，锁定词法基线（`exact_term` Recall@12 `1.000`、`cross_source` `0.944`、`colloquial_paraphrase` `0.000`、`unanswerable` 空引精确率 `0.857`、零租户泄漏，`docs/benchmarks/library-retrieval-baseline-20261201.json`） |
| **D4** | #98 | `216f3a2` | 线程安全统一 `PromptRegistry`（17 套件字节级零漂移、`manifest_sha256: 0c393448...`）与故障隔离 `AgentAdapter` 自动落库 `prompt_bundle_version`/`prompt_sha256`/`tool_schema_sha256` 至 `TraceSpan`/`AgentMetric`（`docs/benchmarks/prompt-registry-manifest-20261201.json`） |
| **D1** | #99 | `d711808` | 36 题（108 项 0–4 档 + 8 组长度偏见对）Judge Golden Set（SHA-256 `5bd59ac4...`）与离线/在线评测器，授权实测 `deepseek-chat` `judge-prompt-v4`（$\kappa_q=0.9628$、$\text{MAE}=2.67$、F1=`1.000`、长度膨胀 `0.0%`）及 `v4` vs `v3` 回归（`docs/benchmarks/judge-meta-eval-20261201.json`） |
| **C5** | #101 | `a5242e3` | 移除 `GET /memory` 只读接口写副作用、`build_memory_context` 全类型 `ACTIVE` 有预算注入、回合后候选提取与 `SINGLETON_SLOTS` `supersedes_id` 原子顶替及下游级联失效（`docs/benchmarks/memory-c5-lifecycle-20261202.json`、`docs/known-issues/reports/wave3/C5.html`） |
| **A1** | #102 | `187691a` | Markdown/QA 父子上下文头切块 + Python AST 代码切块、`content_sha256` 增量 `search_chunks`、`jieba` BM25 + `pgvector` HNSW + `RRF(k=60)` + Cross-Encoder 精排门控（72 题消融 Recall@12 `0.6379→0.9899`、MRR `0.5939→0.9914`、超纲空引精确率 `1.0000`，`docs/benchmarks/archive_v1_synthetic/rag-a1-ablation-20261202.json`、`docs/known-issues/reports/wave3/A1.html`） |
| **A6** | #103 | `ab5e479` | `rank_memories_hybrid` 三维联合记忆排序（`Relevance × Importance × TimeDecay(half_life, floor)` + 身份锚点相关性托底，替换四处 `id DESC` 查询，`server/tests/test_a6_memory_ranking.py`、`docs/known-issues/reports/wave3/A6.html`） |
| **B1** | #104 | `0b7654b` | 受限 ReAct 循环（5 个 `READ_ONLY` 工具、≤5 轮/≤12 次/16k Token 与墙钟硬预算、参数错误转 `error observation` 自愈、收束轮 `tool_choice='none'` + `ObservationMasker` 保 KV-Cache，`server/tests/test_b1_bounded_react.py`、`docs/known-issues/reports/wave3/B1.html`） |
| **K2** | #105 | `d187cec` | `READ_ONLY` vs `PROPOSAL_WRITE` 权限分层、3 个真实写提案工具、`ToolInvocation` 幂等审批账本（双锁同事务提交 + AI 练习题 `PRACTICE_ONLY` 隔离）与 Figma `ToolProposalCard`（`72:134`，`server/tests/test_k2_hitl_tools.py`、`docs/known-issues/reports/wave3/K2.html`） |
| **K1** | #106 | `b046e26` | 20 任务 7 大类多步 Agent 轨迹评测集与独立临时库评测器（完成率与工具 Micro/Macro F1 `1.0000` vs 朴素 `0.1000` vs Schema 劣化消融 `0.6500`，`docs/benchmarks/archive_v1_synthetic/agent-trajectory-k1-20261202.json`、`docs/known-issues/reports/wave3/K1.html`） |
| **B2** | #110 | `8151e41` | 双端共享 `server/app/ai/harness/routing/intent_routing_v1.json`（引擎无关 ASCII 环视）、三级混合意图路由、`FOR NO KEY UPDATE` 无阻塞落库 `DecisionRecord` 与 40 例零泄漏盲测（Macro-F1 `0.3324→0.9693`，`docs/benchmarks/archive_v1_synthetic/routing-b2-hybrid-20261202.json`、`docs/known-issues/reports/wave3/B2.html`） |
| **B4** | #111 | `fd349f1` | `StudySession.active_mode` 数据库 CHECK 显式会话模式字段（消除排除词正则粘性与僵尸面试接管，协同暂停工作流，`server/tests/test_b3_b4_conditional_workflow.py`、`docs/known-issues/reports/wave3/B4.html`） |
| **B3** | #111 | `fd349f1` | 确定性评估信号驱动的 `mock` 自适应面试（澄清≤1/提示≤1/追问≤2/达上限推进/提前收敛 `converge`）与 `project` 代码深挖条件状态图 + Figma `ConditionalWorkflowBanner`（`72:171`，`docs/known-issues/reports/wave3/B3.html`） |
| **C3** | #117 | `e538850` | 稳定前缀锚点、Anthropic `ephemeral` / OpenAI `prompt_cache_key` 方言按能力注入、`cached_tokens` 折价计费与 `assessment_judge_cache` 确定性评分缓存（热轮次 `85.69%` 命中、批改 `-80%` 调用/`25/25` 零漂移，`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`、`docs/known-issues/reports/wave4/C3.html`） |
| **F1** | #118 | `903725e` | 共享 PostgreSQL `assessment_step_outbox`（`(step_id, input_hash)` 唯一键、`fencing_token`、`result_sha256` 防篡改校验及 ACK 门控 TTL），实测跨节点 `kill -9` 接管 0 次重复付费（`docs/benchmarks/f1-f4-outbox-drain-20261203.json`、`docs/known-issues/reports/wave4/F1.html`） |
| **E4** | #119 | `d8adcbd` | `_gather_sources` 独立只读子会话 `asyncio.gather` 并发取证（p50 `349.87→187.38ms / 1.87x`）与 `hybrid_rag` 单 SQL 聚合指纹 + LRU 快速跳过（p50 `61.72→22.87ms / 2.70x`，`docs/benchmarks/archive_v1_synthetic/e4-ttft-prefix-cache-20261203.json`、`docs/known-issues/reports/wave4/E4.html`） |
| **C2** | #120 | `6bbca6f` | 确定性 `Pinned Facts` 永不裁剪约束槽（含否定纠正顶替旧槽位）、Epoch 分块增量 `Rolling Summary`（同 Epoch 内 `16/16` 前缀恒定保 KV-Cache）与三级预算退让（24 轮三档预算保留率 `0%→100%`，`docs/benchmarks/archive_v1_synthetic/c2-long-context-retention-20261203.json`、`docs/known-issues/reports/wave4/C2.html`） |
| **D6** | #120 | `6bbca6f` | `CONTEXT_LENGTH_MARKERS` 双端识别上下文溢出错因归类 `LLM_CONTEXT_TOO_LONG`（与 `LLM_BAD_REQUEST` 脱钩）并在 ReAct 跟进流执行单次 `compact_react_messages_for_retry` (`context_shrink`) 自愈重试（`server/tests/test_c2_d6_context_memory.py`、`docs/known-issues/reports/wave4/D6.html`） |
| **D5** | #121 | `e9c260a` | 只读影子复评端点 `POST /exams/{id}/shadow-review`、`server/app/domains/assessment/grading/shadow_service.py` 与诊断报告 `web/src/components/ShadowJudgePanel.tsx`（放行 `CONFIG_CHANGED` 历史卷对比 MAE/Verdict 一致率且官方成绩/快照 `100%` 不可变，`docs/benchmarks/d5-shadow-judge-20261203.json`、`docs/known-issues/reports/wave4/D5.html`） |
| **K3** | #122 | `d2224cd` | `Trace`/`TraceSpan` 升级 W3C OTel ID、`parent_span_id` 父子树、`gen_ai.*` 语义属性与 OTLP JSON 导出，并按 Figma 设计交付 `web/src/components/observability/GenAISpanTree.tsx`（Observatory 瀑布回放与 Chat 抽屉复用，`docs/known-issues/reports/wave4/K3.html`） |
| **G2** | #123 | `dc5e5ce` | 个人版/公开版双挂载 Owner 鉴权 `/metrics` Exporter（`no-store`）、HTTP/LLM 与 3 条 PG 队列深度/最老年龄指标、404/`UUID`/`short_code` 低基数折叠与 `Dockerfile.seed` 白名单（`docs/known-issues/reports/wave4/G2.html`） |
| **F4** | #124 | `836a908` | Worker `SIGINT`/`SIGTERM` + Windows `--stop-file` 优雅排水、Pre-RPC 无损退回 `QUEUED`、超排水窗 `492.35ms` 主动释租（对比 `45s/180s` TTL）、API `lifespan` 并行收尾及 `Trace` 跨 Session 重绑定（`docs/benchmarks/f1-f4-outbox-drain-20261203.json`、`docs/known-issues/reports/wave4/F4.html`） |

## 附录：历史开工计划（第 0–4 波 v1 底座已收官 + 第 5–8 波工业级真化四大战役 + 第 9 波冻结池，全量 88 项中排程外已完成 16 项 + 本表覆盖 72 项）

> **战略铁律**：第 0–4 波已把网关协议、安全隔离、并发账本、事务性 Outbox、优雅排水与 `D1` 真模型评分校准全部立住；**第 5–8 波（共 15 项，单人专注约 4.3 周，借助多对话并行轨道可压缩至 2.5–3 周）**专门清零 2026-12-03 五轮复审识别的全部「正则/泄题词表伪智能」与「合成/自测跑分水分」，全员拉齐至第一梯队工业级标准。
> **执行铁律**：① 第 5 波（战役 1）已在独立工作树 `feat/battle1-industrial-hybrid-rag` 推进至 Task 5，优先收口合入 `dev` 以解锁第 6–8 波；② 凡涉及前端改动必先在 Figma（`Hs6iSCHD6qytkFfjo9aKDJ`）完成 `standard`/`developer` 双态设计评审再编码；③ CI 离线 Mock 只作回归门禁，严禁再把脚本自测或 `sleep` 合成数据写进 `docs/benchmarks/`；④ 第 9 波（24 项冻结池）依然封存不碰。

### 第 0 波 · 收口与排雷（清掉在途尾单、消灭穿帮硬伤）≈ 2 天
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 0-A | **F3** | 合入 PR #50；在最新 `dev` 基线上重跑并清零 6 个豁免红测文件，立住全绿 CI 门禁 | 无 |
| 0-B | **G1** | 合入 PR #52；打通 API → DB 任务 payload → Worker 日志 → `AgentMetric` 的 `correlation_id` 贯穿 | 0-A |
| 0-C | **I2** | 合入 PR #53（7 篇 ADR）；补齐账本/出站策略/不可信导入与本清单 ACCEPTED 项决策记录 | 无 |
| 0-D | **C6 + I1** | 10 分钟修掉练习题干 `str(notes)` 裸拼 `['` 事故；重写严重过时的 `ARCHITECTURE.md`（对齐 9.7 万行真实架构）；顺手隐藏 `/chat` 未实现的 5 个空壳 Workflow 并删 `server/app/api/v1/exams.py` 死代码 `_score_questions` | 无 |
| 0-E | **F8** | 收尾合入 Wave 1 在途的 Worker 心跳瞬断退避容错、`study_notes` 续租与静默吞错告警 | 无 |

**门禁**：CI 无豁免全绿；一次请求可在 API、Worker、`AgentMetric` 三处用同一 `correlation_id` 检索；演示界面零空壳假功能、题干零 `['`、GitHub 架构文档与代码完全一致。

### 第 1 波 · 原生多轮网关底座与评分护栏（解锁一切 Agent 能力的前提）≈ 1.5 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 1-A `[串行]` | **C7 → B7 → C1** | ① `AgentAdapter` 升级原生 `messages: Sequence[ChatMessage]` 协议，终结单条 `user` JSON 硬塞全量历史与前置检索的反模式；② `ChatCompletionStream` 支持流式 `tool_calls` 分片组装 + Provider Dialect 层 + 进程级 `httpx` 连接池复用 + 无状态 `LLMCallResult` + 异步流式刷盘；③ 统一 `tiktoken`/模型精确分词器 | 0-A、0-B |
| 1-B | **D9** | 评分原文引用规范化匹配（空白折叠 + 全半角标点归一 + 原文坐标反查）+ 最小有效长度与虚词拦截（彻底堵死单字 `"的"` 绕过漏洞）+ 对抗测试集 | 0-A |
| 1-C | **B8** | 网关统一 `generate_structured`（优先 `json_schema` Strict 受限解码，自动降级 `json_object` + 携带精确字段路径的单次修复）+ 工具返回长度裁剪与 Observation Masking 基础组件 | 1-A（`B7`） |

**门禁**：`MockTransport` 跑通完整多轮原生 `[system, user, assistant(tool_calls), tool, assistant]` 流式回路；引用校验 100% 拦截单字/标点绕过且零误杀跨行合法摘录；连接池复用前后建连耗时有实测对比。

### 第 2 波 · 评测基线与索引排障（没有评测数字绝不谈升级）≈ 1 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 2-A | **D1** | Judge Meta-Evaluation Golden Set：30–50 道真实题作答（含长废话对抗样本）人工逐项标定 0–4 档，产出一致率、Weighted Cohen's $\kappa$、总分 MAE 与长度偏见测试脚本 | 1-B |
| 2-B `[串行]` | **A7 → A4** | 先修掉 `A7` 三个硬伤（标识符未精确命中直接 `return 0` 归零、仅文件名 Top-100 截断、面经/笔记全表拉内存）；随即冻结 60–100 条资料库检索评测集（`A4`），跑出切块/向量化前的词法基线 Recall@12 / MRR / 空引率 | 0-A |
| 2-C | **D4** | 全仓 Prompt 与 Tool Schema 统一注册管理（`bundle_version + sha256` 自动随每次调用落库），接入回归对比入口 | 1-A |

**门禁**：`docs/benchmarks/` 下产出两份带 SHA-256 锁定的硬核基线报告（Judge 人工对齐 $\kappa$ 基线 + 资料库检索 Recall/MRR 基线）；此后任何检索或提示词改动无对比数字不准合入。

### 第 3 波 · 三大王牌主战役：Bounded Agent + 结构化切块 Hybrid RAG + 双向 Memory ≈ 2.5–3 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 3-A `[串行]` | **B1 → K2 → K1** | ① 落地 **Bounded ReAct Loop**（5 个只读取证工具 + ≤5 轮 + token/时间/次数三重硬预算 + 参数校验转 error observation 自愈 + 旧轮次 Observation Masking）；② 落地 3 个真实业务写工具（`propose_study_note` / `propose_memory_candidate` / `propose_practice_question`）的读写分层、幂等键与 `ToolInvocation` 持久化审批恢复（HITL）；③ 构建 20 个多步任务轨迹评测集（`K1`），量化工具选择 P/R、完成率与越权拦截率 | 1-A、1-C、2-C |
| 3-B `[串行]` | **A1 → A6** | ① 面经/笔记 Markdown 标题+QA 切块与父子上下文头注入 + 代码函数级切块，建版本化 `search_chunks` 表；② jieba `tsvector` BM25 → `pgvector` HNSW 混合召回 + RRF → Cross-Encoder Rerank，每步跑 `A4` 出消融提升表；③ 记忆召回接入相关性 + 时间衰减联合打分（`A6`） | 2-B |
| 3-C | **C5** | 清除 `GET /memory` 写库副作用；打通全类型已确认记忆进 `study_chat`；新增回合后候选记忆异步提取与存量 `ACTIVE` 冲突替代（`supersedes_id`）演化链 + 端到端回归 | 1-A |
| 3-D `[串行]` | **B2 → B4 → B3** | 前后端意图共享夹具 + 三级混合路由（规则 → Flash 分类 → 低置信反问）；会话显式 `active_mode`；将保留的 `mock`（按失分动态追问）与 `project`（只读子代理代码深挖）升级为确定性信号驱动的条件状态图 | 3-A |

**门禁**：拿出 **3 张王牌实验表**——① RAG 四阶段消融对比表（词法 vs 切块 BM25 vs Hybrid RRF vs +Rerank 的 Recall@12 / MRR / 延迟）；② 20 任务 Agent 轨迹评测报告（完成率、工具准确率、死循环/越界 100% 拦截）；③ 双向记忆"提取→确认→冲突替代→撤回失效"端到端通过回执。

### 第 4 波 · 上下文经济学、AI 原生 Span 树与故障注入（冲击 P6+ / P7 溢价）≈ 1.5–2 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 4-A `[串行]` | **C3 → E4** | 原生多轮前缀对齐开启 Provider Prefix Caching + 评分四元组结果缓存 + 多源并行取证；用 `server/bench_study_chat.py` 跑配对 A/B 实测缓存命中率、单轮成本降幅与项目长问答 TTFT p50/p95 降幅 | 1-A、3-B |
| 4-B | **C2 + D6** | Pinned Facts 固定约束槽 + Schema 化滚动摘要（评测长对话关键约束保留率）+ `context_length_exceeded` 400 自动缩窗重拟合演练 | 1-A |
| 4-C `[串行]` | **K3 → G2** | `TraceSpan` 升级 OpenTelemetry GenAI 语义约定父子 Span 树 + 聊天页/观测台交互式轨迹回放时间轴 UI；暴露 `/metrics` 核心指标与日成本/心跳超时轻量告警 | 0-B、3-A |
| 4-D | **F1 + F4 + D5** | PG `assessment_step_outbox` 表替换单机本地文件 + Worker/API `SIGTERM` 优雅排空释放租约（附 `kill -9` / `SIGTERM` 零重付费故障注入报告）；基于 `D1` 将候选模型只读影子复核产品化并修正报错文案 | 2-A、0-E |

**门禁**：可现场演示一次多轮复杂任务的完整 **OTel GenAI Span 树回放**；有 Prefix Cache 节省比例与 TTFT p95 下降实测报告；`kill -9` 强杀 Worker 后异地/跨进程接管实现 **0 次重复付费 LLM 调用**。

### 第 5 波 · 战役1：多格式KB与真Hybrid RAG（双角色门禁+父子异步索引，已合入 dev 闭环）≈ 1.5 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 5-A `[串行]` | **H9 → A8 → A9** | ① 收尾 `H9`（`standard`/`developer` 双角色注册登录、Owner 签发/实时吊销令牌与前后端 `_debug` 脱敏隔离，后端 `49079f0` 已就位，补齐 Figma `05.6` 前端）；② 收尾 `A8`（宽松协议多格式受限子进程解析 `4e8c5db` + Small-to-Big 异步租约索引器 `ce66799` + Figma `03.8` 纯净知识库工作台与阅读器）；③ 收尾 `A9`（删除 37 维泄题词表与伪精排，完成按需门控 Pre-RAG 改写、精确 Okapi BM25 $\parallel$ `hnsw.iterative_scan`、`RRF(k=60)` + `fastembed`/HTTP 真 Cross-Encoder、同文档最多 3 父块聚合与 Figma `03.9` 深色 `Developer Lens` 四阶检索沙盒） | 3-B、4-A |
| 5-B | **A10** | `memory_items.embedding_512` 持久化真神经网络向量与 `pgvector` HNSW 下推替换内存全量重算（后端 `ce66799` 已就位，随 5-A 集成测试通过并合入 `dev`） | 5-A（`A8`） |
| 5-C `[串行]` | **A11** | 构建 ≥150 篇多格式真实跨领域语料（≥1,500 子块，含 PDF 表格/PPTX 备注/XLSX/DOCX/代码/MD，零自指词表），物理隔离 Dev（40 题标定 Cross-Encoder Sigmoid 阈值）与 Blind Test（≥100 题含否定/跨页表/代词追问/纯中文超纲），真 ONNX + 真 PG16 一次跑完五阶消融并合入 `dev` | 5-A、5-B |

**门禁**：战役 1 全部代码与全量 CI（后端隔离 pytest + 前端 build/test + CI 契约门禁）合入 `dev`；普通用户界面 0 工程黑话、后端响应 0 `_debug` 泄漏；开发者凭未吊销令牌仅可透视本人 `workspace_id`；`docs/benchmarks/rag-a1-industrial-v2-*.json` 落盘千块级零泄题真实消融回执。

### 第 6 波 · 战役2：去正则伪智能（结构化语义信号状态机与记忆治理，已合入 dev 闭环）≈ 1 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 6-A | **B9** | 自适应面试条件状态图去黑话词频正则：先过 `/grill-me` 与 Figma 双态设计，复用 `B8 complete_structured` 由受限小模型输出全行业中立语义评估信号驱动纯确定性 Python 状态机与乐观锁；普通用户只见自然教练反馈，信号树归 `Developer Lens`（对话 `0c0ddac7`） | 5-A（`H9`）、1-C |
| 6-B | **C8** | 双向记忆去固定句式正则与写死 10 槽位：回合后异步 `complete_structured` 抽取跨行业高价值事实候选，依托 `A10` `embedding_512` PG HNSW 召回存量相近 `ACTIVE` 记忆做结构化 NLI 冲突判定（`ADD` / `SUPERSEDE` / `NOOP`），守住人工确认与级联失效护栏（对话 `0c0ddac7`） | 5-B（`A10`）、1-C |
| 6-C | **C9** | 长对话 `Pinned Facts` 与 `Rolling Summary` 去 5 条固定正则：保留 Epoch 分块保 KV-Cache 骨架，升级约束提取与更正消解为真实结构化抽取，并在覆盖多行业自然表达的真实长对话盲测集上重跑真 LLM 评测（对话 `0c0ddac7`） | 1-C（`B8`，可与 6-A/6-B 并行） |

**门禁**：源码中彻底清零面向后端黑话/固定句式的伪智能正则；跨行业（算法/产品/金融/后端）自然口语盲测集由真 LLM 实测通过并落盘；前端状态与记忆变更均经 Figma 双态评审且普通用户零内部枚举码泄漏。

### 第 7 波 · 战役3：真模型实测闭环（路由去假原型+轨迹/缓存/TTFT零水分基准，已合入 dev 闭环）≈ 1 周
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 7-A | **B10** | 意图路由彻底解耦旧 `embed_text_256`：升级 Tier-1 规则 → Tier-2 真轻量模型 Strict Schema 分类（配 LRU/语义短缓存，离线诚实回退 ONNX 原型并标注）→ Tier-3 低置信反问；扩充 ≥100 例跨行业口语盲测集实测真模型 Macro-F1 与 P50/P95（对话 `9ca1c37d`，**可与第 6 波并行开工**） | 5-A（`A9`） |
| 7-B | **K4** | 受限 ReAct 对齐战役 1 多格式知识库 `search_knowledge` 工具契约，扩充跨行业多步轨迹任务集并在真主流模型跑通 `--mode live`，落盘真实完成率、工具选择 P/R/F1、参数自愈率、HITL 拦截率、Token 成本与坏例归因（对话 `9ca1c37d`） | 5-A（`A9`）、5-C（`A11`） |
| 7-C `[串行]` | **C10 → E6** | ① `C10`：清除 `synthetic_transport: true` 报告，在真实支持 Prefix Cache 的上游 API 跑配对 A/B 落盘真实 `cached_tokens` 命中率与账单节省；② `E6`：在真实 PG 千块级知识库负载（`A11`）+ 真实项目库 + 真实记忆表上测并行取证与读写解耦端到端 TTFT P50/P95（清除人工 `sleep`，对话 `9ca1c37d`） | 5-A、5-C、6-C（测最终长对话形态） |

**门禁**：`docs/benchmarks/` 清零所有 `selftest` 满分与 `synthetic_transport` 假睡报告；路由、多步轨迹、Prefix Cache 与端到端 TTFT 四类核心评测 100% 为真模型 + 真数据库实测回执（诚实暴露真实短板与坏例归因）。

### 第 8 波 · 战役4：跨进程观测与讲义重修（Worker指标聚合+OTLP对齐+诚实文档，已闭环）≈ 4 天
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 8-A | **G11** | 打通 Web API 与独立 Worker 进程（`project_worker`/`assessment_worker`/`knowledge_index_worker`）的 Prometheus `/metrics` 跨进程 LLM 指标汇总（兼顾 Windows/无状态容器），按双角色/Owner 权限收口并做真实双进程联调验证（对话 `c5336c7c`，**代码改造可在 5-A 合入后提前与第 7 波并行**） | 5-A（`H9`/`A8`） |
| 8-B | **K5** | 逐字段校验 `/observatory/traces/{id}/otlp` 100% 符合标准 OTel OTLP/HTTP JSON Protobuf 映射并推入真实 Jaeger / Grafana Tempo 展示；补齐战役 1–3 新增关键节点（多格式解析、父子检索、Cross-Encoder 精排、结构化状态评估、路由）父子 Span，收口仅 `developer`/`owner` 可见（对话 `c5336c7c`） | 5-A、6-A、7-A |
| 8-C `[串行]` | **I5** | 全量诚实重修 `本地私有讲义`、`reports/` 与 `KNOWN_ISSUES.md` 面试红线：彻底清除把 `ts_rank_cd` 叫 BM25、把 9 权重公式叫 Cross-Encoder、拿 `selftest 1.0000` 和 `sleep` 假数据当实测的所有暴雷话术，按第 5–8 波真源码与真实回执重建全套讲义与看板（对话 `c5336c7c`） | 5-C、6-A/B/C、7-A/B/C、8-A、8-B |

**门禁**：独立 Worker LLM 指标在 `/metrics` 实测非零；OTLP JSON 直推 Jaeger/Tempo 完整渲染四战役父子 Span 树；全套离线讲义与 `KNOWN_ISSUES.md` 每一个声称指标均 1:1 可溯源至真模型/真语料基准文件，整仓达到无死角第一梯队工业级面试状态。

### 第 9 波 · 冻结备选池（明确接受取舍或低 ROI 延后，求职冲刺期严禁触碰）≈ 0 天
| 轨道 | 项 | 内容 | 依赖 |
|---|---|---|---|
| 9-A | **B5 + B6 + D7 + D8 + J4** | 已正式裁定 `ACCEPTED` 的五项取舍（策略在线自动激活熔断、确定性追问计划、当时暂缓本地代码沙箱与多模态输入，后续范围见 ADR 0019–0021、不做播客听感评测）——只维护 ADR 与面试话术，不写代码 | 0-C |
| 9-B | **D2 + D3 + J1 + J2 + J3** | 低边际收益演进项（自由文本事后抽检、大样本题目难度/画像统计效度、SM-2 曲线、人工映射草稿；原 `A5`、`E5`、`G7`、`G8`、`G9` 已于 2026-12-19 闭环，`F2`、`G10` 已于 2026-12-20 闭环）——拿到满意 Offer 前全部冻结 | 8 波后按需 |
| 9-C | **H6 + H7** | 通用 Web/SaaS 边角工程债（Python 锁文件、注册版会话轮换；原 `H5`、`I3` 已于 2026-12-19 闭环）——与 AI Agent 核心能力无关，冲刺期冻结 | 8 波后按需 |

**门禁**：守住定力！任何想在冲刺期偷做第 9 波"简单体力活"逃避第 5–8 波硬核真化改造与实测的行为，一律视为战略违纪。

### 依赖速查（核心关键路径）
- `F3` / `G1` / `F8` → 第 0 波收口立住全绿门禁与跨进程追踪
- `C7` 原生多轮消息 → `B7` 流式 `tool_calls` 与连接池 → `B8` 受限解码与观察压缩 → `B1` 受限 ReAct 环 → `K2` 真实业务 HITL → `K1` / `K3`（v1 基线）
- `D9` 引用规范化与防单字绕过 → `D1` Judge 人工对齐 Golden Set → `D5` 新模型只读影子复核
- `H9` 双角色令牌门禁与脱敏隔离 → `A8` 多格式解析与 Small-to-Big 异步索引 → `A9` 真神经 Hybrid RAG → `A11` 千块级真语料盲测（第 5 波收口）
- `A8` / `A10` `memory_items.embedding_512` PG HNSW → `C8` 语义 NLI 记忆冲突演化；`H9` + `B8` → `B9` 领域无关结构化面试状态机；`B8` → `C9` 长对话真结构化约束（第 6 波）
- `A9` 知识库 v2 工具契约 + `A11` 千块级真库 → `B10` 路由真轻量 LLM 实测 / `K4` 多步轨迹真模型 `--mode live` 实测；`A8`/`A9`/`A11` + `C9` → `C10` 真 Prefix Cache 实测 → `E6` 真千块级并发 TTFT 实测（第 7 波）
- `H9` + `A8` → `G11` 跨 Worker 进程 `/metrics` 聚合；`H9` + `A9` + `B9` + `B10` → `K5` 标准 OTLP/Jaeger 实测与全链路 Span 补齐 → `I5` 全套讲义与看板诚实重修（第 8 波终验收）

### 里程碑（2027 金三银四上海 65–75w 面试必杀叙事 Checkpoints）
- **M1（第 1 波末 ✅）**："我重构了底层多轮消息与流式工具网关"——终结单 `user` JSON 反模式，打通流式 `tool_calls`、多厂商方言、连接池复用、`json_schema` 受限解码与防绕过引用校验。
- **M2（第 2 波末 ✅）**："任何优化上线前先立离线标尺"——Judge 人工对齐 $\kappa=0.9628$ 基准（真 `deepseek-chat`）与资料库检索基线双双锁定 SHA-256。
- **M3（第 3 波末 ✅ v1）**："搭建受限 ReAct、HITL 幂等审批、显式会话模式与 RAG/Memory v1 骨架"——确立工程边界，为第 5–7 波真模型与神经网络升级铺平接口。
- **M4（第 4 波末 ✅ v1）**："杀不死的事务性 Outbox 与优雅排水底座"——PG `assessment_step_outbox` 在 `kill -9` 跨节点接管下实测 0 次重复付费、`492.35ms` 主动释租与只读 `Shadow Judge`。
- **M5（第 5 波末 · 战役 1 ✅）**："工业级多格式知识库、双角色开发者透视台与真神经 Hybrid RAG"——PR #135/#158 合入 `dev`（`99acab7`），160 篇 / 1,030 父块 / 2,028 子块零泄题盲测 Recall@5 `0.8780`、多轮 Recall@12 `0.9167`、超纲空引 `1.0000`、跨租户泄漏 `0`。
- **M6（第 6 波末 · 战役 2 ✅）**："全行业中立、零硬编码黑话正则的结构化状态机与语义记忆治理"——PR #161 合入 `dev`（`a4b023b`），`B9` 28 例跨行业+对抗否定 `96.43%`（对抗否定 `5/5`）、`C8` 提取 `16/16` + 开放域 NLI `12/12`、`C9` 4 行业 96 轮紧缩保留 `24/24 (100%)` + `2.62x` 压缩 + `64/64` 前缀恒定。
- **M7（第 7 波末 · 战役 3 ✅）**："零水分真模型全链路实测闭环"——PR #162 合入 `dev`（`101c4e3`），归档全部 5 份旧合成报告：B10 的三组历史对比和现行精简凭证分列于上文 B10 条目、`K4` 26 题真 `deepseek-v4-pro` `92.31%` / Micro-F1 `0.9841`（2 坏例诚实归因）、`C10` 真公网缓存 `94.16% / 67.37%`（费用 `-49% ~ -53%`）、`E6` 零假睡 2,083 子块 TTFT `-221.67ms`（诚实定位 CPU ONNX `~2.4s` 瓶颈）。
- **M8（第 8 波末 · 战役 4 终局 ✅）**："跨进程全链路可观测与 100% 源码实证的面试讲义体系"——`G11` 真实双 OS 进程 7 项 `worker_llm_*` 非零且 0 重复计数 + 8 态鉴权矩阵通过、`K5` OTLP/HTTP `k5-v2` 实推 Jaeger 收录 `10/10` 节点（含战役 1–3 全部 7 类子 Span）+ 双角色前端收口、`I5` 全套讲义与红线彻底清零暴雷话术。

### J19. 设备连接与结果不明时的处理 `P1` `ACCEPTED`

依据 [ADR 0019](docs/adr/0019-device-execution-and-transport.md)，当前部署只承诺单 API 进程。交互运行断线后不自动重发，离线任务须明确批准。沙箱任务租约失效后记录结果未知。尚未实测多副本协同、生产反代重载或公网断网恢复，扩容前重新评审。
