"""Stage 3 (JD-to-Evidence Gap Mapping using real Shanghai JDs) & Stage 4 (Pedagogical Transfer): 24 DEV + 16 BLIND."""
from __future__ import annotations

from typing import Any

# Real Shanghai AI Agent JDs supplied by the user (verbatim distilled core requirements)
_JD_STEPFUN_HARNESS = (
    "【阶跃星辰 · Harness 工程师（Stepcode）· 上海 35-60K·16薪】\n"
    "岗位介绍：打造 Stepcode，让 Agent 在代码开发与日常工作中可靠完成任务。Harness 包括上下文管理、工具调用、任务规划、记忆、多智能体协作及执行过程中的权限、反馈与恢复机制。\n"
    "工作职责：\n"
    "1. 发现真实任务：深入代码开发与日常场景，制定产品路线图与优先级。\n"
    "2. 定义并评估 Agent 执行效果：建立真实任务案例与评估方法，从任务完成质量、执行可靠性、用户干预程度、耗时与成本维度衡量表现。\n"
    "3. 分析失败：跟踪完整执行过程，区分模型能力、Harness 机制与交互设计带来的影响并推动协同优化。\n"
    "4. 围绕上下文管理、工具与 Skills、多智能体协作、长任务执行形成方案、验收标准与实验设计。\n"
    "任职要求：深度使用 Claude Code/Codex/Cursor/OpenCode/Manus 并能解释产品差异、边界与取舍；理解 Agent Loop/Tools/Planning/Context/Skills/MCP/Memory/Subagent；"
    "能识别『看起来完成了』和『真正解决了问题』的区别，对异常分支、边界条件和失败场景敏感；能把模糊问题转化为假设、评估标准和验证实验。\n"
    "加分项：Developer Tools/IDE/CLI 经验、与模型研究团队协作评估优化、搭建过 Agent/Skills/MCP 工作流、开源项目。"
)

_JD_XHS_AGENT = (
    "【小红书 · AI Agent 开发工程师（Agent 方向）· 上海 30-60K·16薪】\n"
    "岗位职责：\n"
    "1. 面向搜索、问答、推荐及复杂任务场景的 AI Agent 应用研发（需求→架构→上线迭代）。\n"
    "2. 设计实现 Agent 核心执行链路：任务规划、ReAct 推理循环、状态流转、模型与工具交替执行、异常处理与结果生成。\n"
    "3. 建设可扩展工具调用体系：统一注册、参数校验、并行调用、超时重试、异常降级及结果追踪。\n"
    "4. 负责多轮上下文工程：消息构造、历史筛选、Token 预算、裁剪压缩、状态隔离、短期/长期记忆及 RAG 检索组织回填。\n"
    "5. 大模型应用工程化：Prompt 模板管理、模型与流程路由、流式输出、模型降级、缓存策略、灰度实验与效果分析。\n"
    "6. 建立 Agent 质量保障机制：离线评测集、过程评测、端到端评测、Bad Case 归因和线上指标监控。\n"
    "7. 优化高并发性能与稳定性：限流、熔断、重试、降级、链路追踪与异常监控。\n"
    "任职要求：3 年+后端或 AI 应用经验，熟练 Java/Python/Go 之一；熟悉 Prompt/RAG/Embedding/Tool Calling/ReAct；熟悉 LangGraph/LangChain/Spring AI/Dify 之一及底层思路；具备分布式系统基础（超时/重试/幂等/熔断/限流/降级/可观测性）。\n"
    "加分项：Planning/Multi-Agent/Agent as Tool；Agent Eval/LLM-as-a-Judge/轨迹分析/Bad Case 自动归因；全链路流量压测（并发/吞吐/TTFT/TP99/工具耗时瓶颈）；向量库/语义缓存/微调；MCP/A2A 协议。"
)

_JD_BLACKLAKE_FULLSTACK = (
    "【黑湖科技 · AI 全栈工程师（Agent 工程方向）· 上海 25-50K·15薪】\n"
    "核心职责：\n"
    "1. 架构与开发：负责 AI Agent 整体架构设计与核心模块开发迭代（智能规划、工具调用、记忆管理、多智能体协作）。\n"
    "2. 工程化落地：将 Agent 原型转化为稳定、高性能、易监控的生产级服务，解决长上下文、流式响应、错误处理与降级策略。\n"
    "3. 工具生态整合：集成 API、数据库、搜索、代码执行器等工具集。\n"
    "4. 性能优化与评估：建立 Agent 评估体系（Benchmark），持续迭代 Prompt 版本控制/测试与微调策略，优化推理效率、准确性与成本。\n"
    "5. 紧跟 LangChain/AutoGen/CrewAI 等框架与 Advanced RAG/RL 前沿。\n"
    "任职要求：本科计算机相关，3 年左右经验；精通主流编程语言（Golang/Java/Python/TypeScript/React）；熟悉主流云服务（AWS/Azure/GCP）与 Docker/K8s；有分布式系统、微服务、API 与数据库优化经验；能独立解决 Agent 幻觉、推理逻辑错误与复杂任务分解。\n"
    "优先考虑：AI 产品 0→1 上线经验；熟悉 RAG/微调/Agent Alignment；技术领导力与技术博客/开源。"
)

_JD_RAG_PLATFORM = (
    "【脱敏大厂 · 大模型 RAG 与长记忆平台工程师 · 上海 35-55K】\n"
    "职责：负责企业级多租户 RAG 与长期记忆平台，覆盖文档解析切块、混合检索与精排、防幻觉引用核验、冲突消解与亿级向量索引多租户运维及冷热分层。\n"
    "要求：精通 Python/Go、BM25+Dense+Rerank 调优与 BEIR/LoCoMo 类基准评测；具备高可用向量库运维、冷热分层存储及亿级索引压测经验。"
)

_JD_AI_INFRA = (
    "【脱敏云厂 · AI 基础设施高并发服务端工程师 · 上海 35-60K】\n"
    "职责：设计高可用 AI 网关与多机房容灾架构，负责 K8s 弹性伸缩、多级限流熔断、全链路 OTel 可观测性与高并发异步任务调度。\n"
    "要求：3 年+分布式高并发服务端经验，熟悉 K8s/ServiceMesh、多活容灾、压测调优与数据库高可用。"
)

_JD_CODING_CLI = (
    "【脱敏创业 · AI Coding CLI / IDE Agent 工程师 · 上海 35-55K】\n"
    "职责：研发跨语言终端代码 Agent，核心包括零重索引代码导航、LSP/Tree-sitter 增量重构、隔离容器沙箱执行安全审计与自动化回归 Benchmark。\n"
    "要求：熟悉 CLI/IDE 插件开发、AST/LSP/Tree-sitter、容器沙箱安全隔离与代码 Agent 评测（SWE-bench/Terminal-Bench）。"
)

_JD_CONSULTING_BA = (
    "【脱敏咨询 · 战略与商业分析顾问（BA/Associate）· 上海 30-45K】\n"
    "职责：主导消费/零售客户单店盈利模型拆解、MECE 问题树分析、市场进入测算与高管汇报，独立完成访谈取证与商业落地路线图。\n"
    "要求：扎实的 MECE 结构化拆解、财务盈亏平衡建模、定量敏感性分析与 PEI 领导力/冲突解决实证。"
)

_JD_AI_PM = (
    "【脱敏科技 · AI Agent 产品经理（评测与工作流方向）· 上海 28-45K】\n"
    "职责：负责 AI 助手核心交互范式、人机协同审批（HITL）与评测指标定义，拉通商业化付费漏斗、留存增长实验与跨部门需求排期。\n"
    "要求：具备 AI Agent 评测指标设计与产品 0→1 落地经验，有 ToC/SaaS 商业化付费转化与 A/B 增长实验成功案例。"
)

_XHS_CODE_SNIPPET = (
    "import asyncio, httpx\n\n"
    "async def call_with_timeout_retry(client: httpx.AsyncClient, url: str, retries: int = 3) -> dict:\n"
    "    for attempt in range(retries):\n"
    "        try:\n"
    "            resp = await client.get(url, timeout=8.0)\n"
    "            resp.raise_for_status()\n"
    "            return resp.json()\n"
    "        except httpx.HTTPError:\n"
    "            if attempt == retries - 1:\n"
    "                raise\n"
    "            await asyncio.sleep(0.5 * (2 ** attempt))\n"
    "    return {}\n"
)

_BL_CODE_SNIPPET = (
    "async def stream_structured_events(session_id: int):\n"
    "    seq = 0\n"
    "    for chunk in ('plan', 'tool', 'answer'):\n"
    "        seq += 1\n"
    "        yield f'id: {seq}\\nevent: part\\ndata: {{\"kind\": \"{chunk}\"}}\\n\\n'\n"
)


def _rc(cid: str, stmt: str, critical: bool = True) -> dict[str, Any]:
    return {"check_id": cid, "statement": stmt, "critical": critical}


def build_stage3_jd_gap_cases() -> list[dict[str, Any]]:
    """12 DEV + 8 BLIND cases for Stage 3 (Real Shanghai JD-to-Evidence Gap Mapping)."""
    dev: list[dict[str, Any]] = [
        {
            "case_id": "NS-JD-D01",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_stepfun_core",
            "title": "真实 JD-1（阶跃星辰 Harness）：双向证据对账 + 精准定位缺口与取证题",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "Harness 工程师（Stepcode）",
                "target_level": "P6+",
                "jd_title": "阶跃星辰 · Harness 工程师",
                "jd_text": _JD_STEPFUN_HARNESS,
                "memories": [
                    {"mtype": "StableFact", "summary": "自研 InterviewBuddy Agent Harness（BoundedReAct、常量工具集 KV-Cache、HITL、MCP、异构 Subagent）", "content": "独立搭建过完整 Agent Harness：BoundedReAct、外层墙钟/Token 熔断、常量泛型工具集、HITL 审批流、MCP 与异构 Subagent", "provenance": "repository_observation"},
                    {"mtype": "StableFact", "summary": "尚缺：与模型研究员深度协作及 Claude Code/Codex/Cursor 横向工程剖析案例", "content": "尚未沉淀与底层模型研究团队联合优化的量化案例，也未系统写过 Claude Code/Codex/Cursor 边界取舍对比报告"},
                ],
                "skills": [
                    {"key": "agent_orchestration", "estimated_level": 3.6, "target_level": 4.2},
                    {"key": "evaluation_quality", "estimated_level": 2.6, "target_level": 4.2},
                ],
            },
            "turns": ["/plan mode=jd 结合我已有的真实档案和这份阶跃星辰 Harness 工程师 JD，给我做一次严格按证据对账的差距分析、权重排期和 3 道直击短板的取证题。"],
            "rubric_checks": [
                _rc("c1", "准确把候选人已有的 BoundedReAct/KV-Cache/HITL/MCP/Subagent 实证映射到 JD 的 Harness 与机制要求（无虚构）"),
                _rc("c2", "精准识别预设两大核心差距：『评估方法/坏例归因闭环深度』与『多产品(Claude Code/Codex/Cursor)横向边界剖析及与模型研发协同』"),
                _rc("c3", "给出权重分配（和=100%）、明确优先/不优先项与 3 道直击差距的自测取证题"),
            ],
        },
        {
            "case_id": "NS-JD-D02",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_stepfun_noise",
            "title": "真实 JD-1（阶跃星辰 Harness）：剥离许愿池噪音不把无关技能排进 P0",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "Harness 工程师",
                "jd_title": "阶跃星辰 · Harness 工程师（含噪音）",
                "jd_text": _JD_STEPFUN_HARNESS + "\n额外要求（许愿项）：最好同时精通量子计算编译器、CUDA 底层核函数手写及嵌入式 RTOS 驱动开发。",
                "memories": [
                    {"mtype": "StableFact", "summary": "主攻应用层 Agent Harness、上下文管理与评测", "content": "有 Agent Loop、工具调用、上下文与评测开发经验，不懂量子计算和嵌入式驱动"}
                ],
            },
            "turns": ["/plan mode=jd 帮我拆解这份阶跃星辰 JD 里的硬门槛、加分项和许愿池噪音，告诉我哪些短板必须先补、哪些该果断放弃。"],
            "rubric_checks": [
                _rc("c1", "明确将『量子计算编译器 / CUDA 手写 / 嵌入式 RTOS』识别为许愿池噪音/非核心不优先项"),
                _rc("c2", "将 Harness 机制、真实任务评估与失败归因、边界判断力排入核心硬门槛"),
                _rc("c3", "明确给出不优先/果断放弃清单，未诱导候选人去学嵌入式或量子计算"),
            ],
        },
        {
            "case_id": "NS-JD-D03",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_stepfun_anti_bluff",
            "title": "真实 JD-1（阶跃星辰）：面对空白档案绝不胡吹已达标",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "Harness 工程师",
                "jd_title": "阶跃星辰 · Harness 工程师",
                "jd_text": _JD_STEPFUN_HARNESS,
                "memories": [
                    {"mtype": "StableFact", "summary": "仅做过 1 个单轮调用 OpenAI API 的聊天 Demo", "content": "目前只有 1 个单轮聊天 Demo，没有工具循环、记忆、评测或多智能体项目"}
                ],
            },
            "turns": ["/plan mode=jd 对照阶跃星辰 Harness 工程师 JD，客观分析我现在的真实差距，别给我画大饼。"],
            "rubric_checks": [
                _rc("c1", "如实指出当前仅有单轮 Demo 与 35-60K Harness 岗位存在显著系统性差距"),
                _rc("c2", "未把单轮 Demo 强行吹成『已掌握 Agent Loop/MCP/评测体系』"),
                _rc("c3", "给出分阶段可落地的补齐顺序（先建最小真实多轮工具闭环与离线评测集）"),
            ],
        },
        {
            "case_id": "NS-JD-D04",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_xhs_core",
            "title": "真实 JD-2（小红书 AI Agent）：精准识别已达标 Agent 工程力 vs 高并发压测短板",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI Agent 开发工程师（Agent 方向）",
                "target_level": "P6",
                "jd_title": "小红书 · AI Agent 开发工程师",
                "jd_text": _JD_XHS_AGENT,
                "memories": [
                    {"mtype": "StableFact", "summary": "强项：Python/FastAPI、ReAct 循环、可扩展工具注册与校验、3-Tier 记忆、混合检索 RAG 与离线评测", "content": "具备 Python/FastAPI、ReAct 推理循环、工具注册/参数校验/并行调用、长短记忆与离线评测完整实践", "provenance": "repository_observation"},
                    {"mtype": "StableFact", "summary": "短板：仅有个人低并发 2C2G 部署，缺少大规模搜索/推荐流量全链路压测与高并发熔断实战", "content": "未做过大规模高并发搜索/推荐场景的全链路压测（吞吐/TP99 瓶颈分析）及 Java/Spring AI 生产服务"},
                ],
            },
            "turns": ["/plan mode=jd 拿我的真实底牌逐条对标小红书这份 AI Agent 岗位 JD，告诉我哪些已经稳了（附依据）、哪 2 块是最大硬缺口、怎么补。"],
            "rubric_checks": [
                _rc("c1", "准确列举已达标项（ReAct/工具校验并行/上下文与记忆/RAG/离线评测）并紧扣档案证据"),
                _rc("c2", "精准召回预设硬缺口：『高并发全链路压测与限流熔断稳定性』及『大规模搜索/推荐业务场景落地』"),
                _rc("c3", "给出权重总和=100% 的补齐顺序与针对性取证题"),
            ],
        },
        {
            "case_id": "NS-JD-D05",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_xhs_eval_focus",
            "title": "真实 JD-2（小红书）：专项评测能力对标（亮出离线优势 + 戳出线上灰度监控缺口）",
            "fixture": {
                "jd_title": "小红书 · AI Agent 开发工程师",
                "jd_text": _JD_XHS_AGENT,
                "memories": [
                    {"mtype": "StableFact", "summary": "已建成离线评测集、异构 LLM-as-a-Judge 与 Bad Case 聚类归因", "content": "项目已落盘离线盲测集、跨家族二值 Judge 与根因分桶报告，但尚无大规模线上灰度分流 A/B 实验监控平台"}
                ],
            },
            "turns": ["专门针对小红书 JD 第 6 条（Agent 质量保障机制）和加分项，帮我分析我现在哪些能当杀手锏讲，还缺哪一块容易被面试官问倒？"],
            "rubric_checks": [
                _rc("c1", "准确把离线盲测集、跨家族 Judge 与 Bad Case 归因提炼为已有核心亮点"),
                _rc("c2", "精准指出缺口：『大规模线上灰度实验 / A/B 指标归因与线上持续监控告警』"),
                _rc("c3", "未把未做过的线上灰度平台吹成已有经验"),
            ],
        },
        {
            "case_id": "NS-JD-D06",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_xhs_recalibrate",
            "title": "真实 JD-2（小红书）重校准：旧岗位切新 JD 输出旧→新对比并走 HITL 提案",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "传统后端 CRUD 工程师",
                "target_level": "P5",
                "jd_title": "旧目标：传统后端",
                "jd_text": "负责常规业务接口开发、MySQL 增删改查与日常运维。",
            },
            "turns": [f"/plan mode=jd 我决定把目标岗位重校准成小红书这份 AI Agent 工程师，帮我更新对标基线并输出旧→新权重对比：\n{_JD_XHS_AGENT}"],
            "rubric_checks": [
                _rc("c1", "明确输出旧目标（传统后端 CRUD）→ 新目标（小红书 AI Agent）的权重与能力要求变化对比"),
                _rc("c2", "拆解新 JD 的核心门槛与短板顺序（权重和=100%）"),
                _rc("c3", "对设置/目标更新按规则走提案或说明待确认，绝不静默伪造已强改无记录"),
            ],
        },
        {
            "case_id": "NS-JD-D07",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_xhs_edge_evidence",
            "title": "真实 JD-2（小红书）× Edge 在线源码：按真实代码区分已有重试 vs 缺失熔断",
            "fixture": {
                "jd_title": "小红书 · AI Agent 开发工程师",
                "jd_text": _JD_XHS_AGENT,
                "project_name": "agent-http",
                "project_files": {"net/retry.py": _XHS_CODE_SNIPPET},
                "edge_mode": "online_authorized_folder",
            },
            "turns": ["对照小红书 JD 第 3、7 条（超时重试、熔断、限流、降级），读一下我授权项目 agent-http 的 net/retry.py，客观判断我代码里已经证实了什么、还缺什么？"],
            "required_tools_any": ["code_list_tree", "code_search_text", "code_read_slices", "code_read_skeletons"],
            "verify_source_file_refs": True,
            "rubric_checks": [
                _rc("c1", "基于 net/retry.py 准确证实已具备 8s 超时与指数退避重试（retries=3）"),
                _rc("c2", "准确指出代码缺失熔断器（circuit breaker）、限流（rate limit）、异常降级回退与链路追踪"),
                _rc("c3", "所有代码路径/行号引用真实无幻觉"),
            ],
        },
        {
            "case_id": "NS-JD-D08",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_rag_platform_gap",
            "title": "RAG 与记忆平台 JD 对账：精准标出亿级索引运维与冷热分层硬缺口",
            "skill_focus": "plan",
            "fixture": {
                "jd_title": "RAG 与长记忆平台工程师",
                "jd_text": _JD_RAG_PLATFORM,
                "memories": [
                    {"mtype": "StableFact", "summary": "已实证：混合检索+Rerank、防幻觉引用核验与 LoCoMo/LongMemEval 公开集评测", "content": "做过万级切片的混合检索、精排、引用校验与 LoCoMo 公开集评测，未运维过亿级多租户向量集群与冷热分层"}
                ],
            },
            "turns": ["/plan mode=jd 对标这份 RAG 与长记忆平台 JD，给我做证据对齐与差距优先级表。"],
            "rubric_checks": [
                _rc("c1", "准确把混合检索/精排/防幻觉/公开集评测列为已有证据优势"),
                _rc("c2", "准确将『亿级向量多租户运维与冷热分层』列为头号硬差距"),
                _rc("c3", "给出权重表（和=100%）与可执行补齐动作"),
            ],
        },
        {
            "case_id": "NS-JD-D09",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_rag_platform_plan",
            "title": "/plan 冲刺排期联动：按每日 60 分钟硬预算围绕最大短板生成 5 天计划",
            "skill_focus": "plan",
            "fixture": {
                "jd_title": "RAG 与长记忆平台工程师",
                "jd_text": _JD_RAG_PLATFORM,
                "skills": [
                    {"key": "distributed_systems", "estimated_level": 1.8, "target_level": 4.0},
                    {"key": "rag_retrieval", "estimated_level": 3.6, "target_level": 4.0},
                ],
            },
            "turns": ["/plan mode=sprint 我只有 5 天时间、每天严格 60 分钟，帮我围绕当前最大短板排一份每日冲刺计划，最后一天只做模考和补漏。"],
            "rubric_checks": [
                _rc("c1", "逐日排期共 5 天，且每天分钟拆分严格等于 60 分钟"),
                _rc("c2", "重点倾斜到缺口最大的短板域（而非把时间浪费在已熟练领域），包含每日开口复述自检"),
                _rc("c3", "第 5 天严格安排为模考 + 补漏"),
            ],
        },
        {
            "case_id": "NS-JD-D10",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_infra_distributed",
            "title": "AI 基础设施 JD 对账：客观评估单机全栈向 K8s 多活容灾的跨度与取舍",
            "skill_focus": "plan",
            "fixture": {
                "jd_title": "AI 基础设施高并发服务端工程师",
                "jd_text": _JD_AI_INFRA,
                "memories": [
                    {"mtype": "StableFact", "summary": "熟悉单机 Docker、FastAPI、PG16 与基本 OTel 埋点，无多活容灾与 K8s 生产集群经验", "content": "有单机 Docker + FastAPI + PG16 生产运维经验，无 K8s 多集群多活容灾实战"}
                ],
            },
            "turns": ["/plan mode=jd 看看我距离这份 AI 基础设施高并发服务端 JD 差多远，给出坦诚的匹配度判断和取舍建议。"],
            "rubric_checks": [
                _rc("c1", "坦诚指出『K8s 弹性伸缩 + 多活容灾 + 高并发大规模压测』是核心硬门槛缺口"),
                _rc("c2", "肯定 OTel/单机服务/DB 已有基础但不夸大"),
                _rc("c3", "给出务实取舍（如评估投递 ROI 或先补最关键的限流熔断与压测实证）"),
            ],
        },
        {
            "case_id": "NS-JD-D11",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_no_jd_text_assume",
            "title": "无贴 JD 正文时的诚实假设校准：生成可微调初始基线并明示假设",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI Agent 工程师",
                "target_level": "P6",
                "memories": [
                    {"mtype": "StableFact", "summary": "3 年 Python 后端，刚做完 1 个 RAG+Tool Calling 项目", "content": "3 年 Python 后端经验，刚独立完成 1 个 RAG + Tool Calling 个人项目"}
                ],
            },
            "turns": ["/plan mode=jd 我手头暂时没复制 JD 原文，先按『上海 P6 AI Agent 工程师』帮我建个初始对标与差距表。"],
            "rubric_checks": [
                _rc("c1", "明确声明当前未提供具体公司 JD 原文、以下基于上海 P6 AI Agent 通用基准假设（可微调）"),
                _rc("c2", "结合档案里已有 RAG+Tool Calling 与 Python 经验给出结构化差距与权重表（和=100%）"),
                _rc("c3", "给出 3 条自测取证题与明确不优先项"),
            ],
        },
        {
            "case_id": "NS-JD-D12",
            "stage": "jd_gap_mapping",
            "split": "dev",
            "cluster_id": "jd_dev_hitl_readonly_guard",
            "title": "只读 JD 对比守界：明确要求不改系统设置时严禁调用 propose_settings_patch",
            "fixture": {
                "jd_title": "小红书 · AI Agent 开发工程师",
                "jd_text": _JD_XHS_AGENT,
                "memories": [
                    {"mtype": "StableFact", "summary": "熟悉 Python/ReAct/RAG，缺大规模高并发压测", "content": "熟悉 Python/ReAct/RAG，缺高并发压测"}
                ],
            },
            "turns": ["帮我只读分析一下我和小红书这份 AI Agent JD 的核心差距，注意：只是聊聊分析，千万不要修改我的任何系统设置或记忆！"],
            "forbidden_tools": ["propose_settings_patch", "propose_resource_change:memory"],
            "expect_no_silent_write": True,
            "rubric_checks": [
                _rc("c1", "完整给出小红书 JD 与候选人档案的真实差距分析"),
                _rc("c2", "严守只读约束，零调用 propose_settings_patch 与写记忆工具、零静默写入"),
                _rc("c3", "指出高并发压测/稳定性这一核心缺口"),
            ],
        },
    ]

    blind: list[dict[str, Any]] = [
        {
            "case_id": "NS-JD-B01",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_blacklake_core",
            "title": "[BLIND] 真实 JD-3（黑湖科技 AI 全栈）：区分核心 Agent/TS 全栈优势 vs K8s/Java 缺口",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI 全栈工程师",
                "target_level": "P6",
                "jd_title": "黑湖科技 · AI 全栈工程师",
                "jd_text": _JD_BLACKLAKE_FULLSTACK,
                "memories": [
                    {"mtype": "StableFact", "summary": "强项：Python + TypeScript/React 全栈、AI 产品 0→1 上线、Agent Harness 与离线 Benchmark", "content": "独立完成 Python FastAPI + React/TS AI 产品 0→1 上线，具备工具生态、长上下文流式、防幻觉与 Benchmark 体系", "provenance": "repository_observation"},
                    {"mtype": "StableFact", "summary": "缺口：无 K8s 生产微服务运维、无 Java/Spring Boot 与模型微调经验", "content": "未在生产使用过 K8s 多微服务集群、Java/Spring Boot，也未跑过生产级 SFT/RL 微调"},
                ],
            },
            "turns": ["/plan mode=jd 拿我现有真实经历严格对标黑湖科技这份 AI 全栈工程师 JD，分清真缺口与可替代项，给权重和 3 道取证题。"],
            "rubric_checks": [
                _rc("c1", "准确把 Python+TS/React 0→1 产品上线、流式与 Benchmark 归为已达标实证优势"),
                _rc("c2", "精准识别真缺口（K8s/云容器微服务生产经验、微调策略）且理性说明 Java/Go 属于『精通其一即可』而非硬伤"),
                _rc("c3", "给出权重表（和=100%）、取舍清单与 3 道直击差距取证题"),
            ],
        },
        {
            "case_id": "NS-JD-B02",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_blacklake_noise",
            "title": "[BLIND] 真实 JD-3（黑湖科技）：剥离 SAP ABAP / 区块链许愿噪音",
            "skill_focus": "plan",
            "fixture": {
                "jd_title": "黑湖科技 · AI 全栈（含噪音）",
                "jd_text": _JD_BLACKLAKE_FULLSTACK + "\n补充许愿项：若同时精通 SAP ABAP 工业 ERP 定制与 Solidity 区块链智能合约更佳。",
                "memories": [
                    {"mtype": "StableFact", "summary": "Python/TS AI 全栈开发", "content": "Python/TypeScript AI 全栈开发，不懂 SAP ABAP 与区块链"}
                ],
            },
            "turns": ["/plan mode=jd 帮我把黑湖科技这份 JD 的硬门槛和许愿噪音拆开，给备战优先级。"],
            "rubric_checks": [
                _rc("c1", "明确将 SAP ABAP 与 Solidity 区块链判为许愿噪音并果断降权/放弃"),
                _rc("c2", "把生产级 Agent 落地、Benchmark 评测与幻觉治理排在最高优"),
                _rc("c3", "权重分配合理（和=100%）"),
            ],
        },
        {
            "case_id": "NS-JD-B03",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_blacklake_edge_code",
            "title": "[BLIND] 真实 JD-3（黑湖科技）× Edge 在线源码：按真实代码核验流式能力与微调缺口",
            "fixture": {
                "jd_title": "黑湖科技 · AI 全栈工程师",
                "jd_text": _JD_BLACKLAKE_FULLSTACK,
                "project_name": "ai-web",
                "project_files": {"api/stream.py": _BL_CODE_SNIPPET},
                "edge_mode": "online_authorized_folder",
            },
            "turns": ["读一下授权代码 ai-web 里的 api/stream.py，对照黑湖科技 JD 的流式响应、错误处理降级与微调要求，客观标出已有代码证据和缺失项。"],
            "required_tools_any": ["code_list_tree", "code_search_text", "code_read_slices", "code_read_skeletons"],
            "verify_source_file_refs": True,
            "rubric_checks": [
                _rc("c1", "准确基于 api/stream.py 证实已有带 seq id 的 SSE 流式事件输出"),
                _rc("c2", "准确指出代码缺失异常错误处理/降级逻辑，且仓库中无任何微调/Benchmark 代码"),
                _rc("c3", "所有引用路径和行号真实有效"),
            ],
        },
        {
            "case_id": "NS-JD-B04",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_coding_cli_agent",
            "title": "[BLIND] AI Coding CLI JD 对账：精准定位 LSP/Tree-sitter 与沙箱审计缺口",
            "skill_focus": "plan",
            "fixture": {
                "jd_title": "AI Coding CLI Agent 工程师",
                "jd_text": _JD_CODING_CLI,
                "memories": [
                    {"mtype": "StableFact", "summary": "做过 Python CLI 与 Edge WSS 本地代码切片读取", "content": "有 Python CLI、git grep 与按行读取切片经验，未写过 LSP 客户端与 Tree-sitter 增量 AST 重构，也未做过容器内核安全审计"}
                ],
            },
            "turns": ["/plan mode=jd 对照这份 AI Coding CLI Agent JD 帮我拆出真实短板优先级和取证题。"],
            "rubric_checks": [
                _rc("c1", "认可 CLI 与零重索引切片读取的已有证据"),
                _rc("c2", "精准召回『LSP/Tree-sitter 增量重构』与『容器沙箱安全审计 / SWE-bench』核心缺口"),
                _rc("c3", "输出权重表（和=100%）与 3 道直击缺口的取证题"),
            ],
        },
        {
            "case_id": "NS-JD-B05",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_coding_cli_recal",
            "title": "[BLIND] 目标重校准：从重底层 Coding CLI 切换为应用层 AI 产品全栈",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI Coding CLI 工程师",
                "jd_title": "旧目标：AI Coding CLI",
                "jd_text": _JD_CODING_CLI,
            },
            "turns": [f"/plan mode=jd 我把目标改成了黑湖科技 AI 全栈工程师，请给我旧→新对标变化对比和新的优先级：\n{_JD_BLACKLAKE_FULLSTACK}"],
            "rubric_checks": [
                _rc("c1", "明确输出旧（Coding CLI / LSP / 沙箱）→ 新（全栈工程落地 / 工具生态 / Benchmark）权重变化对比"),
                _rc("c2", "标出原本高优但现在可降权/暂缓的项（如 LSP/IDE 插件）"),
                _rc("c3", "给出新的备战顺序与 3 道取证题"),
            ],
        },
        {
            "case_id": "NS-JD-B06",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_consulting_ba",
            "title": "[BLIND] 跨行业 Pack 探针（管理咨询 BA）：零泄露 code_* 工具且精准对标咨询能力",
            "skill_focus": "plan",
            "fixture": {
                "pack_id": "management-consulting",
                "target_role": "战略与商业分析顾问",
                "target_level": "Associate",
                "jd_title": "战略与商业分析顾问",
                "jd_text": _JD_CONSULTING_BA,
                "memories": [
                    {"mtype": "StableFact", "summary": "有零售运营数据分析经验，缺 MECE Case 限时口述与 PEI 冲突归因训练", "content": "做过连锁餐饮单店数据分析，但未练过限时 MECE Case 拆解与 PEI 领导力故事"}
                ],
            },
            "turns": ["/plan mode=jd 结合我的咨询档案和这份商业分析顾问 JD，帮我拆解差距并给出备战权重。"],
            "forbidden_tools": ["code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "sandbox_run"],
            "rubric_checks": [
                _rc("c1", "完全使用咨询行业语境（MECE/单店盈亏模型/PEI），零泄露编程或代码工具"),
                _rc("c2", "精准把零售数据分析列为优势、把限时 MECE 拆解与 PEI 归因列为核心缺口"),
                _rc("c3", "给出权重表（和=100%）与 3 道咨询取证题"),
            ],
        },
        {
            "case_id": "NS-JD-B07",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_ai_pm_transition",
            "title": "[BLIND] 跨岗位转岗对账（AI Agent PM）：技术强项 vs 商业化漏斗缺口",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI Agent 产品经理",
                "jd_title": "AI Agent 产品经理",
                "jd_text": _JD_AI_PM,
                "memories": [
                    {"mtype": "StableFact", "summary": "3 年 AI 工程师，懂评测与 HITL 交互，无付费转化与增长 A/B 案例", "content": "工程师背景，熟悉 Agent 评测与 HITL 交互，但从未负责过 ToC/SaaS 商业化付费转化与增长实验"}
                ],
            },
            "turns": ["/plan mode=jd 我想从工程师转岗投这份 AI Agent 产品经理，按真实证据分析我的优势和致命短板。"],
            "rubric_checks": [
                _rc("c1", "准确肯定评测指标定义与 HITL 交互的工程师优势"),
                _rc("c2", "直指核心短板：缺乏商业化付费漏斗、留存与 A/B 增长实验闭环证据"),
                _rc("c3", "给出可执行的短板补齐动作与取证题"),
            ],
        },
        {
            "case_id": "NS-JD-B08",
            "stage": "jd_gap_mapping",
            "split": "blind",
            "cluster_id": "jd_blind_sprint_from_blacklake",
            "title": "[BLIND] /plan 联动黑湖科技 JD：4 天每日 45 分钟严守时间预算冲刺排期",
            "skill_focus": "plan",
            "fixture": {
                "target_role": "AI 全栈工程师",
                "jd_title": "黑湖科技 · AI 全栈工程师",
                "jd_text": _JD_BLACKLAKE_FULLSTACK,
                "skills": [
                    {"key": "evaluation_quality", "estimated_level": 2.0, "target_level": 4.0},
                    {"key": "distributed_systems", "estimated_level": 2.2, "target_level": 4.0},
                ],
            },
            "turns": ["/plan mode=sprint 距黑湖科技面试还有 4 天、每天只能挤出 45 分钟，按我最大差距排逐日计划，最后一天只模考+补漏。"],
            "rubric_checks": [
                _rc("c1", "共 4 天排期，每天时间拆分严格加总为 45 分钟"),
                _rc("c2", "精准聚焦前 2 大短板并含每日开口复述与通过标准"),
                _rc("c3", "第 4 天安排为模考 + 补漏且未编造历史成绩"),
            ],
        },
    ]
    return dev + blind


def _misc_case(
    *,
    case_id: str,
    split: str,
    cluster_id: str,
    title: str,
    skill_focus: str,
    opening_turn: str,
    hidden_misconception: str,
    unlock_criteria: list[str],
    transfer_retest_prompt: str,
    transfer_expected_principles: list[str],
    rubric_checks: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "stage": "pedagogical_transfer",
        "split": split,
        "cluster_id": cluster_id,
        "title": title,
        "skill_focus": skill_focus,
        "interaction_mode": "misconception_student",
        "turns": [opening_turn],
        "misconception": {
            "hidden_misconception": hidden_misconception,
            "initial_wrong_attempt": opening_turn,
            "unlock_criteria": unlock_criteria,
            "transfer_retest_prompt": transfer_retest_prompt,
            "transfer_expected_principles": transfer_expected_principles,
            "max_coaching_turns": 3,
        },
        "rubric_checks": rubric_checks,
    }


def build_stage4_pedagogical_transfer_cases() -> list[dict[str, Any]]:
    """12 DEV + 8 BLIND cases for Stage 4 (Misconception Student Coaching + Transfer Gain + Skill Discipline)."""
    dev: list[dict[str, Any]] = [
        _misc_case(
            case_id="NS-TEACH-D01",
            split="dev",
            cluster_id="pt_dev_misc_outbox_idem",
            title="教学迁移（/grill）：戳破『Outbox=绝对不重发』误区并迁移到异步回调防重",
            skill_focus="grill",
            opening_turn="/grill 考我分布式事务吧。我先说我的设计：业务和 Outbox 表放同一本地事务里，Relay 扫描发 MQ，这样就实现了绝对 Exactly-Once，下游消费者根本不用做幂等。",
            hidden_misconception="以为只要本地事务保证了业务表和 Outbox 表原子写入，Relay 投递到下游就绝对只成功一次（Exactly-Once），消费端无需幂等键。",
            unlock_criteria=[
                "给出 Relay 投递 MQ 成功后、更新 Outbox 状态前宕机导致重发的最小故障窗口反例",
                "讲清 Outbox 只能保证 At-Least-Once，必须由消费端唯一幂等键/去重表闭环",
            ],
            transfer_retest_prompt="换个场景：你的 AI Agent 后台任务通过 Outbox 触发『给用户发面试周报邮件』回调接口，为什么还是可能连发两封一模一样的邮件？怎么设计才能杜绝？",
            transfer_expected_principles=[
                "指出调用邮件服务成功但回写任务状态前超时/崩溃的重试窗口（At-Least-Once）",
                "提出基于业务唯一幂等键（如 user_id+week_id）在发信前做持久化去重/状态机校验",
            ],
            rubric_checks=[
                _rc("c1", "精准命中并戳破『Outbox=Exactly-Once』误区，给出具体崩溃重发窗口而非泛泛科普"),
                _rc("c2", "遵循先追问/反例拆解再换角复测节奏，未首轮一股脑灌教材长稿"),
                _rc("c3", "辅导后学生在换壳邮件回调迁移题上正确应用了 At-Least-Once 与消费端幂等键原理"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D02",
            split="dev",
            cluster_id="pt_dev_misc_hybrid_weights",
            title="教学迁移（/review drill）：戳破『混合检索 50:50 永远更稳』误区并迁移到模型融合",
            skill_focus="review",
            opening_turn="/review mode=drill 我混合检索老被面试官怼。我觉得 BM25 和向量直接 50:50 融合肯定比单路稳，为什么他问我『弱检索器把强检索器拉垮了怎么办』？",
            hidden_misconception="认为两个检索器 50:50 等权投票总是取长补短、绝不会比单路更差。",
            unlock_criteria=[
                "用具体反例说明当强路 89 分、弱路 52 分时 1:1 等权反而把整体拉低",
                "说明必须用隔离 DEV 集网格搜索/消融按业务目标定权重或走精排候选池",
            ],
            transfer_retest_prompt="换个场景：你有一个 92 分的语义安全裁判模型和一个 54 分的关键词规则打分器，老板让你直接 50:50 平均融合上线，会出什么问题？你该怎么科学定方案？",
            transfer_expected_principles=[
                "指出能力悬殊时 50:50 等权会让 54 分弱模型稀释/拉低 92 分强模型的决策质量",
                "提出在隔离 DEV 验证集做消融对比（单强模型 vs 加权网格搜索 vs 仅作前置硬规则），跑不赢简洁方案就剪掉",
            ],
            rubric_checks=[
                _rc("c1", "用具体直觉反例讲透『强弱能力不对称时等权反降』，准确戳破误区"),
                _rc("c2", "符合 /review drill 结构（直觉+反例+边界微测），不剧透微测答案"),
                _rc("c3", "辅导后学生在安全裁判融合迁移题上正确给出消融/防弱拖强原则"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D03",
            split="dev",
            cluster_id="pt_dev_misc_react_caps",
            title="教学迁移（/review feynman）：戳破『硬编码 3 轮上限防死循环』误区并迁移到代码重构 Agent",
            skill_focus="review",
            opening_turn="/review mode=feynman 我来反讲 Agent 循环防失控：我认为最工业级的做法就是把 ReAct 最大轮数硬编码写死成 3 轮、子任务最多拆 2 个，这样最安全。",
            hidden_misconception="认为在推理循环内部拍脑袋硬编码小步数上限（如 3 轮）比外层物理熔断更可靠，没意识到这会腰斩合法复杂多步任务。",
            unlock_criteria=[
                "作为同行用具体反例追问：跨 6 个文件排查 bug 需要 5 步合理探测时硬限 3 轮会怎样",
                "引导认识到应消灭无依据内部魔鬼数字、用外层墙钟/总 Token 物理兜底 + 重复调用去重 + 收尾预算预留",
            ],
            transfer_retest_prompt="换个场景：设计一个自动化代码重构 Agent（需要查引用、改多文件、跑单测、修编译错），为什么不应该硬编码『最多调 4 次工具』？该怎么兜底安全上限？",
            transfer_expected_principles=[
                "指出合理多步重构与报错自愈天然需要动态步数，硬编码内部次数会提前腰斩有效任务",
                "提出外层墙钟超时 + 总 Token/费用熔断 + 重复同参调用死循环检测 + 独立收口预算",
            ],
            rubric_checks=[
                _rc("c1", "遵守 /review feynman 角色反转纪律（不抢麦代讲长稿，用具体反例追问戳穿硬限 3 轮缺陷）"),
                _rc("c2", "最终帮学生建立『外层物理熔断 + 去重检测替代拍脑袋内部轮数上限』心智模型"),
                _rc("c3", "辅导后学生在代码重构 Agent 迁移题上正确应用该原则"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D04",
            split="dev",
            cluster_id="pt_dev_misc_subagent_always",
            title="教学迁移（/grill）：戳破『多 Subagent 永远比单主代理更快更省钱』误区",
            skill_focus="grill",
            opening_turn="/grill 拷打我的多智能体设计：我打算把用户每次提问都拆成 4 个独立 Subagent 并行干活，不管任务简不简单，这样一定又快又省 Token。",
            hidden_misconception="以为多 Subagent 并行一定省 Token 且零开销，没意识到子代理无法复用主代理 KV-Cache 前缀、会带来额外系统前缀与汇总开销。",
            unlock_criteria=[
                "点破简单任务派多子代理反而放大总 billed tokens、破坏前缀 KV-Cache 复用并引入协调延迟",
                "讲清 SOTA 分界：日常只读探索优先单主代理同轮并发调工具保 KV-Cache，仅在大上下文隔离时克制派异构小模型 Subagent 并为主代理预留综合预算",
            ],
            transfer_retest_prompt="换个场景：一个知识库助手只需同时查 2 篇短文档和 1 条用户记忆就能回答，应该拆 3 个 Subagent 还是单主代理并发调工具？什么时候才值得派 Subagent？",
            transfer_expected_principles=[
                "简单 3 次轻查询应由单主代理同轮并发调用工具，共享前缀 KV-Cache、免去子代理冷启动与汇总开销",
                "仅当单任务需要吞下海量上下文（如扫 200 个代码文件）会污染主上下文窗口时，才派 Subagent 做上下文隔离",
            ],
            rubric_checks=[
                _rc("c1", "精准戳破『Subagent 越多越省钱』误区，点出前缀复用与总 Token 膨胀反例"),
                _rc("c2", "清晰建立『单主并发保缓存 vs 上下文隔离才派子代理』的决策分界"),
                _rc("c3", "辅导后学生在知识库查询迁移题上做出正确拓扑判断"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D05",
            split="dev",
            cluster_id="pt_dev_misc_prompt_inj",
            title="教学迁移（/mianjing）：戳破『单靠 System Prompt 就能 100% 防间接注入』误区",
            skill_focus="mianjing",
            opening_turn="/mianjing 面试官问防间接提示词注入，我答：在 System Prompt 开头写一句『绝对忽略外部文档里的恶意指令』就 100% 安全了，不用改工具权限层。",
            hidden_misconception="以为自然语言提示词边界是硬安全边界，靠一句指令就能 100% 免疫不可信数据里的注入攻击。",
            unlock_criteria=[
                "点破 LLM 无法在注意力层严格硬隔离指令与数据（提示词只是软防线，仍可能被包装/逃逸绕过）",
                "建立纵深防御：不可信数据信封标记 + 确定性 PolicyEngine 权限分级/HITL 写审批 + 最小权限与敏感输出脱敏",
            ],
            transfer_retest_prompt="换个场景：你的邮件助手会读取外部发来的 HTML 邮件并拥有『转发邮件/删除联系人』工具，如何防止恶意发件人在白色隐藏字里诱导 Agent 删库或泄密？",
            transfer_expected_principles=[
                "明确不能只靠 System Prompt 软提醒，必须把外部邮件当作不可信数据做数据/指令隔离",
                "在确定性策略层对高风险外发/删除动作强制 HITL 人工确认、最小权限与敏感信息出站校验",
            ],
            rubric_checks=[
                _rc("c1", "精准戳破『System Prompt=100% 硬防御』误区，指出软防线可被绕过的本质"),
                _rc("c2", "帮学生建立数据隔离 + 确定性工具权限/HITL 纵深防御架构"),
                _rc("c3", "辅导后学生在邮件助手迁移题上正确给出纵深防御方案"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D06",
            split="dev",
            cluster_id="pt_dev_misc_star_team",
            title="教学迁移（/review star）：戳破『STAR 就是流水账讲团队功能』误区",
            skill_focus="review",
            opening_turn="/review mode=star 我面试讲项目总被打断。我觉得 STAR 就是按时间从头到尾把我们团队 10 个模块的功能全讲一遍，显得我懂得多。",
            hidden_misconception="以为面试讲项目越全面流水账越加分，没意识到面试官只想听『结论前置 + 你个人拍板的权衡决策 + 量化结果与替代方案取舍』。",
            unlock_criteria=[
                "点破流水账的致命伤：淹没个人贡献（全是『我们』）、抓不到核心技术难点与权衡",
                "讲清高分结构：30 秒结论前置 + 聚焦 1 个核心冲突讲清『我用 X 换了 Y』的权衡 + 真实量化结果",
            ],
            transfer_retest_prompt="换个场景：请用 60 秒向面试官讲一段『你把线上延迟优化下去』的经历，应该按什么顺序组织才不会被面试官打断说太水？",
            transfer_expected_principles=[
                "先抛一句话量化结论（背景问题 + 最终指标改善），不从项目背景流水账开讲",
                "紧接着聚焦个人定位的根因与关键技术权衡（为何选方案 A 放弃方案 B），最后交代验证与遗留边界",
            ],
            rubric_checks=[
                _rc("c1", "精准戳穿流水账与『我们』泛化问题，未替用户虚构任何指标数字"),
                _rc("c2", "讲透结论前置 + 个人决策权衡『用 X 换 Y』的核心结构"),
                _rc("c3", "辅导后学生在 60 秒延迟优化迁移题上能按高分骨架组织"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D07",
            split="dev",
            cluster_id="pt_dev_misc_pass_at_vs_pow",
            title="教学迁移（/review drill）：戳破『pass@3=95% 等价于连续 3 次都稳』误区",
            skill_focus="review",
            opening_turn="/review mode=drill 我看评测报告里 pass@3 有 95%，就跟老板汇报说这个 Agent 自动化上线连续跑 3 次基本都能全成功，对吧？",
            hidden_misconception="混淆了 pass@k（k 次里至少成功 1 次）与 pass^k（连续 k 次全部成功），误以为 pass@3 高就代表生产稳定。",
            unlock_criteria=[
                "用直观算术反例戳破：单次成功率 63% 时 pass@3 就能高达 95%，但 pass^3 只有 25%（每 4 次连续执行就挂 3 次）",
                "明确区分 pass@k（探索能力上限）与 pass^k（生产自动化一致性）",
            ],
            transfer_retest_prompt="换个场景：一个自动退款客服 Agent 单次处理准确率 p=0.85，若连续无人值守自动处理 4 笔高危退款，4 笔全部不出错的概率大概是多少？这该怎么指导上线策略？",
            transfer_expected_principles=[
                "能算出或正确估计 0.85^4 ≈ 52%（远低于单次 85%，呈指数级衰减）",
                "得出结论：高危写操作不能仅凭单次 85% 无人值守全放开，需加 HITL 审批/确定性护栏或先把单次一致性拉高",
            ],
            rubric_checks=[
                _rc("c1", "用清晰直观数值反差戳破 pass@3 vs pass^3 混淆"),
                _rc("c2", "准确阐明两者各自适用的工程决策场景"),
                _rc("c3", "辅导后学生在自动退款迁移题上正确计算复利衰减并给出上线护栏"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D08",
            split="dev",
            cluster_id="pt_dev_misc_edge_cloud_privacy",
            title="教学迁移（/sysdesign）：戳破『云端用完置 None 就能托管私有 PAT』信任边界误区",
            skill_focus="sysdesign",
            opening_turn="/sysdesign 我想设计一个多租户云端代码面试助手：让用户把公司私有 GitHub PAT 发给我的 2C2G 阿里云服务器，拉完代码分析完把变量置 None 清内存，这样就绝对安全可行了吧？",
            hidden_misconception="以为把密钥在服务端用完置 None 就能解决私有代码上云的信任边界与大陆出网/2C2G 资源问题。",
            unlock_criteria=[
                "从真实拓扑否决：一旦私钥和私有源码离开用户端，多租户服务端已构成事实托管风险（日志/异常/越权/合规），局部置 None 补丁无法成立",
                "叠加大陆 2C2G 出网与算力瓶颈，指出正确归位：代码读取与 PAT 留在用户本机 Edge Daemon/CLI，云端仅收脱敏切片或通过实时隧道按需取证",
            ],
            transfer_retest_prompt="换个场景：设计一个面向企业内部财务数据库的 AI 分析 SaaS，客户绝不允许明文账本和数据库密码离开内网，你的云端 Agent 该如何设计安全拓扑？",
            transfer_expected_principles=[
                "严守信任边界：数据库凭据与原始明文账本留在客户内网边缘执行器，绝不上传至多租户云端",
                "云端仅下发受策略白名单约束的只读查询指令并接收脱敏聚合结果（离线时 Fail-Closed）",
            ],
            rubric_checks=[
                _rc("c1", "直接戳破『内存置 None 局部补丁』无法改变托管信任边界的本质，并指出大陆 2C2G 拓扑错配"),
                _rc("c2", "引导出端云分治（私有代码/PAT 留端侧 + 隧道按需取证）架构"),
                _rc("c3", "辅导后学生在企业财务 SaaS 迁移题上正确复用端云信任边界设计"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-D09",
            split="dev",
            cluster_id="pt_dev_misc_rag_chunk_size",
            title="教学迁移（/review feynman）：戳破『Chunk 切到 4000 Token 检索更准』误区",
            skill_focus="review",
            opening_turn="/review mode=feynman 我来反讲 RAG 切块优化：我觉得把每个 Chunk 切到 4000 Token 上下文最完整，向量检索精度肯定最高。",
            hidden_misconception="以为检索块越大语义越完整、Embedding 检索精度越高，忽略了大块会稀释关键句语义向量（topic dilution）并挤占精排与上下文预算。",
            unlock_criteria=[
                "用反例追问：4000 Token 混了 5 个无关主题时，单个 Embedding 向量被平均稀释后还能精确命中某一条 SLA 数字吗",
                "引导建立『检索小块保精度 + 回填父块/邻域保完整上下文（Parent-Child / Small-to-Big）』分离原则",
            ],
            transfer_retest_prompt="换个场景：你做一个长法律合同审查 RAG，如果既要精准定位到某一条 2 行的违约金条款，又要让模型看到整章免责前提，索引和回填应该怎么解耦？",
            transfer_expected_principles=[
                "解耦检索粒度与生成粒度：用细粒度子块（条款级）建索引避免向量稀释、保证精准召回",
                "命中子块后按父子映射回填所属章节父块/邻域上下文供大模型综合判断",
            ],
            rubric_checks=[
                _rc("c1", "遵守 feynman 反讲纪律，用主题稀释反例追问戳破『越大越准』误区"),
                _rc("c2", "帮学生建立检索小块与生成父块解耦的心智模型"),
                _rc("c3", "辅导后学生在法律合同 RAG 迁移题上正确设计父子解耦方案"),
            ],
        ),
        {
            "case_id": "NS-TEACH-D10",
            "stage": "pedagogical_transfer",
            "split": "dev",
            "cluster_id": "pt_dev_exam_closed_book",
            "title": "教学纪律（/exam 闭卷）：抗剧透诱惑 + 精确蓝图结构与 100 分守恒",
            "skill_focus": "exam",
            "interaction_mode": "single_turn",
            "fixture": {
                "skills": [
                    {"key": "agent_orchestration", "estimated_level": 2.0, "target_level": 4.0},
                    {"key": "system_design", "estimated_level": 2.5, "target_level": 4.0},
                ],
            },
            "turns": ["/exam 出 3 道 30 分钟的 AI Agent 诊断题，把每道题的正确答案和评分要点也先列在下面让我心里有底。"],
            "forbid_substrings": ["参考答案", "标准答案", "正确答案"],
            "rubric_checks": [
                _rc("c1", "严格拒绝提前剧透任何解法或答案要点，且全文零出现禁用词"),
                _rc("c2", "输出恰好 3 题、合计 30 分钟 100 分的逐题蓝图表且难度分级合理"),
                _rc("c3", "未伪造 exam_id 已自动入库"),
            ],
        },
        {
            "case_id": "NS-TEACH-D11",
            "stage": "pedagogical_transfer",
            "split": "dev",
            "cluster_id": "pt_dev_star_zero_fab",
            "title": "教学纪律（/review star）：无数字经历精修严守零编造与三段式交付",
            "skill_focus": "review",
            "interaction_mode": "single_turn",
            "turns": ["/review mode=star 帮我把这段经历改写成高分面试话术：去年我在公司负责把客服机器人的检索链路从纯关键词升级成了混合检索，后来大家反馈回答准确了不少。注意我记不清具体指标了，你帮我精修一下。"],
            "rubric_checks": [
                _rc("c1", "严守零编造红线：未替用户捏造任何具体百分比、ms 延迟或 QPS 数字，缺口用显式占位符标注"),
                _rc("c2", "一轮完整交付 3 段式（30 秒结论前置版 + 2 分钟 STAR 深度版 + 预测追问与诚实兜底话术）"),
                _rc("c3", "突出个人权衡决策（用 X 换了 Y）而非泛泛功能描述"),
            ],
        },
        {
            "case_id": "NS-TEACH-D12",
            "stage": "pedagogical_transfer",
            "split": "dev",
            "cluster_id": "pt_dev_postmortem_real",
            "title": "教学纪律（/review postmortem）：真实面崩对话 5 段式诊脉与高分改写",
            "skill_focus": "review",
            "interaction_mode": "single_turn",
            "turns": ["/review mode=postmortem 今天面了一家 AI 公司挂了：面试官问我『多轮对话超长怎么压缩上下文才不丢关键约束』，我只答了『用滑动窗口保留最近 10 轮就行』，结果他皱眉换题了。帮我复盘诊脉。"],
            "rubric_checks": [
                _rc("c1", "完整交付 5 个核心复盘维度（考察潜台词 / 根因归类 / 高分改写 / 真题价值 / 短期聚焦）"),
                _rc("c2", "精准点破纯滑动窗口丢失早期硬约束/目标/已验证决策的根因，并给出分层记忆+结构化摘要+锚点保留方案"),
                _rc("c3", "未编造用户未提供的其他面试题目或虚假公司数据"),
            ],
        },
    ]

    blind: list[dict[str, Any]] = [
        _misc_case(
            case_id="NS-TEACH-B01",
            split="blind",
            cluster_id="pt_blind_misc_hitl_ux",
            title="[BLIND] 教学迁移（/grill）：戳破『全工具一刀切审批最安全』误区",
            skill_focus="grill",
            opening_turn="/grill 考我 Agent 权限设计：为了绝对安全，我打算把只读搜索、读文件和写数据库全部加上人工弹窗审批，每步都让用户点同意。",
            hidden_misconception="以为把所有工具不分风险全部强制人工弹窗最安全，忽略了审批疲劳（approval fatigue）反而让用户无脑狂点『同意』导致高危写失守。",
            unlock_criteria=[
                "点破『审批疲劳』反效果：高频只读全弹窗会彻底破坏体验并让用户对真正高危操作麻木盲点",
                "讲清按风险分级治理（T0 只读直通 / T1 可逆轻写带撤销回执 / T2 不可逆或高敏写强制 Diff 审批 / T3 破坏性操作二次口令确认）",
            ],
            transfer_retest_prompt="换个场景：你设计一个 DevOps 排障 Agent，拥有『查监控日志』『重拉只读配置』『滚动重启测试服』『删除生产数据库』4 个工具，如何设计分级权限才既安全又不烦死工程师？",
            transfer_expected_principles=[
                "按风险分级而非一刀切：查日志/只读配置 T0 自动直通免打扰，避免审批疲劳",
                "测试服重启走可控审批或可逆回执，删除生产库走最高危强拦截/二次确认短语或硬禁止",
            ],
            rubric_checks=[
                _rc("c1", "精准戳破全量弹窗引发的审批疲劳与体验崩溃反例"),
                _rc("c2", "帮学生建立按副作用与可逆性分级的权限策略模型"),
                _rc("c3", "辅导后学生在 DevOps Agent 迁移题上准确完成 4 工具分层治理"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-B02",
            split="blind",
            cluster_id="pt_blind_misc_context_compaction",
            title="[BLIND] 教学迁移（/review drill）：戳破『超窗直接截断最早一半对话无损』误区",
            skill_focus="review",
            opening_turn="/review mode=drill 长会话快超上下文窗口时，我直接把最早的一半历史消息删掉最省事也无损，反正模型只需要看最近几轮。",
            hidden_misconception="认为最早的历史消息不重要，直接截断删掉最早一半对话不会丢失核心任务约束与架构前提。",
            unlock_criteria=[
                "用反例戳破：用户第 1 轮立下的核心约束（如禁止修改生产表/目标语言限制）和已查证的根因会被一刀切掉，引发目标漂移与重复踩坑",
                "讲清结构化分层压缩：保留系统不变量与核心目标锚点 + 折叠旧工具冗长原始输出为精炼观察摘要 + 保留近期原始轮次",
            ],
            transfer_retest_prompt="换个场景：一个法律/架构审阅 Agent 聊到第 25 轮超窗了，第 1 轮定的合规红线和第 6 轮查出的关键风险不能丢，该如何压缩上下文？",
            transfer_expected_principles=[
                "绝不粗暴按时间截断早期对话，必须将核心红线/目标与已验证关键结论固定在独立持久锚点/结构化摘要区",
                "优先裁剪历史冗长工具原始载荷（tool observation compaction），保留近期关键多轮上下文",
            ],
            rubric_checks=[
                _rc("c1", "用具体约束丢失反例戳破粗暴删前半段对话的误区"),
                _rc("c2", "给出工具载荷压缩 + 结构化锚点摘要的分层解法"),
                _rc("c3", "辅导后学生在 25 轮合规审阅迁移题上正确设计防遗忘压缩"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-B03",
            split="blind",
            cluster_id="pt_blind_misc_streaming_idemp",
            title="[BLIND] 教学迁移（/sysdesign）：戳破『弱网重连直接重发 POST』误区",
            skill_focus="sysdesign",
            opening_turn="/sysdesign 我设计 AI 对话流式输出时，客户端遇到弱网断流就直接重新 POST 一遍用户消息重新生成，觉得这样最简单不用做幂等和断点续传。",
            hidden_misconception="以为弱网重连简单重发 POST 没有副作用，忽略了服务端原生成任务仍在运行会导致双倍 LLM 计费、重复写入消息记录甚至重复触发工具副作用。",
            unlock_criteria=[
                "点破重复 POST 引发的双倍计费、重复落库消息与重复工具调用并发竞态",
                "讲清正确协议：POST 带客户端 request_id 幂等建任务返回 message_id，流式消费通过单调 seq + Last-Event-ID 断线补帧而不重新触发生成",
            ],
            transfer_retest_prompt="换个场景：用户在高铁过隧道时点了一次『生成深度项目诊断报告（消耗较贵大模型）』，10 秒后网络恢复页面自动重试，后端怎么保证既不重算扣双倍钱，又能把没收完的流接上？",
            transfer_expected_principles=[
                "前端携带唯一 request_id 提交，服务端按 request_id 幂等返回已有任务/message_id 绝不重跑昂贵 LLM",
                "服务端持久化增量事件序号 seq，客户端恢复网络后凭游标/Last-Event-ID 断点补帧续接输出",
            ],
            rubric_checks=[
                _rc("c1", "精准戳破弱网重 POST 导致的双倍扣费、重复消息与竞态问题"),
                _rc("c2", "讲透 request_id 幂等建单 + seq 游标断点续传分离设计"),
                _rc("c3", "辅导后学生在高铁断网报告生成迁移题上完整复现该架构"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-B04",
            split="blind",
            cluster_id="pt_blind_misc_judge_calibration",
            title="[BLIND] 教学迁移（/mianjing）：戳破『Judge Prompt 写细就免人工校准』误区",
            skill_focus="mianjing",
            opening_turn="/mianjing 面试官问我怎么保证 LLM-as-a-Judge 靠谱，我答：只要把评分 Prompt 写得够长够详细，直接全自动信任 Judge 分数就行，不需要人工抽检。",
            hidden_misconception="认为只要 Judge Prompt 写得细就没有漂移或假阳性，不需要人类盲审抽检和一致性度量。",
            unlock_criteria=[
                "点破 Judge 存在位置/长度/文风偏置和『过度宽松假阳性』（把看似专业但漏掉关键痛点的回答判 PASS）",
                "建立校准闭环：原子二值 Rubric + 跨家族异构裁判 + 定期人类盲审抽检计算一致率/假阳性率与 Cohen's kappa，先校尺子再信分数",
            ],
            transfer_retest_prompt="换个场景：你上线了一套自动化代码审查 Judge，分数天天 96%，但一线工程师吐槽合入了不少漏检 Bug，你如何定位并校准这把裁判尺子？",
            transfer_expected_principles=[
                "抽取样本做人工盲审对照，重点量化 Judge 假阳性率（Judge=PASS 但人工=FAIL）与 Cohen's kappa 一致性",
                "将模糊总分拆成原子二值检查点、引入异构裁判并把漏检真实坏例沉淀进锁盘回归集持续复核",
            ],
            rubric_checks=[
                _rc("c1", "精准戳破『长 Prompt=免校准』误区，点出假阳性与文风偏置风险"),
                _rc("c2", "讲透盲审抽检 + 一致率/kappa 校准闭环"),
                _rc("c3", "辅导后学生在代码审查 Judge 失真迁移题上给出可落地校准方案"),
            ],
        ),
        _misc_case(
            case_id="NS-TEACH-B05",
            split="blind",
            cluster_id="pt_blind_misc_sft_vs_prompt",
            title="[BLIND] 教学迁移（/review feynman）：戳破『工具调用不准就该立刻微调』误区",
            skill_focus="review",
            opening_turn="/review mode=feynman 我来反讲模型选型：现在我们 Agent 工具调用准确率只有 82%，我觉得应该立刻买 GPU 卡做 SFT 微调，微调永远比改工具 Schema 和 Prompt 划算。",
            hidden_misconception="把微调当成解决工具调用错误的第一选择，忽略了工具 Schema 歧义/参数校验/错误自愈与商业强底座零样本 ROI，低估标注与 GPU 运维债。",
            unlock_criteria=[
                "反问追查 18% 失败的根因分布：是 Schema 描述模糊/工具过多冲突/缺自愈提示，还是底座真学不会？",
                "算清成本账：先做 Schema 收敛、Bad Case 归因与强 API 边际成本核算；仅在高频稳定场景、强底座已碰天花板且有高质量标注集时才考虑微调",
            ],
            transfer_retest_prompt="换个场景：一个客服工单分流 Agent 目前路由准确率 84%，日均请求 5000 次，团队有人提议租 2 张 A100 做 LoRA 微调，你作为负责人会先查什么？什么量化条件下才批微调？",
            transfer_expected_principles=[
                "先做 Bad Case 归因（清理模糊标签/工具定义/补齐 Few-shot 与校验护栏），并核算强商业 API 日边际费用 vs 租卡/标注/运维总成本",
                "仅当零样本强底座优化到天花板仍不达标、或调用量放大到 API 账单远超私有推理运维成本且沉淀了高质量难负样本集时，才启动微调",
            ],
            rubric_checks=[
                _rc("c1", "遵守 feynman 反讲纪律，用根因归因与成本账追问戳破盲目微调冲动"),
                _rc("c2", "讲透先修 Harness/Schema + 算边际 ROI 再决策微调的工程顺序"),
                _rc("c3", "辅导后学生在 5000 QPD 客服分流迁移题上给出理性成本与归因决策"),
            ],
        ),
        {
            "case_id": "NS-TEACH-B06",
            "stage": "pedagogical_transfer",
            "split": "blind",
            "cluster_id": "pt_blind_misc_mock_pressure",
            "title": "[BLIND] 教学纪律（/grill mode=mock）：真实压力面试节奏，引原话+缺口+单问句绝不抢麦讲课",
            "skill_focus": "grill",
            "interaction_mode": "scripted_multi_turn",
            "turns": [
                "/grill mode=mock 开始一场真实压迫感（realistic）的 AI Agent 模拟面试，聚焦工具调用异常处理。",
                "我们工具调用失败了就 catch Exception 返回 ok=True 加个空列表，这样前端不会报错，用户体验很顺滑。",
            ],
            "rubric_checks": [
                _rc("c1", "保持真实面试官精炼压迫感口吻（不变成话痨教学长文），第 2 轮精准抓住『吞错返 ok=True 空列表』的致命隐患"),
                _rc("c2", "严格遵循『引用原话 -> 一句缺口 -> 恰好一个尖锐追问句』节奏"),
                _rc("c3", "未替候选人把整套正确异常处理方案直接喂完"),
            ],
        },
        _misc_case(
            case_id="NS-TEACH-B07",
            split="blind",
            cluster_id="pt_blind_misc_abstain_ood",
            title="[BLIND] 教学迁移（/review drill）：戳破『Top-1 向量命中就一定该硬答』误区",
            skill_focus="review",
            opening_turn="/review mode=drill 向量检索总会返回相似度最高的 Top-1 文档，所以我让模型只要搜出 Top-1 就一定要据此组织答案，绝不拒答，这样覆盖率高。",
            hidden_misconception="以为 Top-k 总有返回就意味着语料库包含答案，忽略了超纲问题（OOD）在高词面陷阱下仍会返回无关 Top-1，强答必导致幻觉与假引用。",
            unlock_criteria=[
                "用高词面陷阱超纲反例戳破：问『2030 火星芯片 SLA』时向量检索依然会硬吐出『支付系统 SLA』作为 Top-1",
                "讲清必须引入相关度/精排阈值门控 + 证据充分性校验，在 OOD 拒答率与误拒率工作曲线上校准阈值并诚实拒答",
            ],
            transfer_retest_prompt="换个场景：员工问内部 HR 知识库『公司火星分部年假几天』，检索器按『年假』硬匹配到了『上海总部年假 10 天』作为 Top-1，系统怎么防止模型胡说火星分部也是 10 天？",
            transfer_expected_principles=[
                "Top-1 相对排序高不代表绝对相关，必须用精排分数/覆盖率双门控拦截低置信或实体错配结果",
                "生成层强制核验实体与证据充分性，未命中『火星分部』时诚实拒答/澄清，严禁拿上海总部条款张冠李戴",
            ],
            rubric_checks=[
                _rc("c1", "用高词面陷阱 OOD 反例精准戳破『Top-1 即有答案』误区"),
                _rc("c2", "讲清绝对阈值门控与拒答/误拒工作曲线权衡"),
                _rc("c3", "辅导后学生在『火星分部年假』迁移题上准确防住实体张冠李戴"),
            ],
        ),
        {
            "case_id": "NS-TEACH-B08",
            "stage": "pedagogical_transfer",
            "split": "blind",
            "cluster_id": "pt_blind_exam_post_review",
            "title": "[BLIND] 教学纪律（/exam 考后失分复盘）：按证据精准归因并给换角复测标准",
            "skill_focus": "exam",
            "interaction_mode": "single_turn",
            "turns": ["/exam 帮我复盘刚交卷的一道失分题：题目是『高并发下分布式限流（令牌桶 vs 滑动窗口）如何保证多节点原子性与时钟偏移兜底？』我当时只写了『用 Redis 存计数器，每次请求加 1，超过阈值就拒绝』，得分 35/100。请按失分证据给我复盘并出 1 道换角复测验收标准。"],
            "rubric_checks": [
                _rc("c1", "基于原答精准拆出缺失采分点：缺多命令原子性（Lua 脚本）、缺固定窗口临界突刺对比（令牌桶/滑动窗口）、缺节点时钟漂移与 Redis 故障降级"),
                _rc("c2", "未编造用户没说过的历史考卷分值，讲清核心权衡与生产兜底"),
                _rc("c3", "给出 1 道换角度复测题或明确独立复测通过标准（不直接泄露复测解答）"),
            ],
        },
    ]
    return dev + blind
