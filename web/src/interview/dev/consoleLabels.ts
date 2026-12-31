/** Presentation labels only. Replay payloads, filters and exports keep their original values. */
const sources: Record<string, string> = {
  exam_generation: "出卷", exam_creation: "出卷", exam_scoring: "测评评分", assessment_scoring: "测评评分",
  assessment_shadow_review: "评分影子复核", project_autopilot: "项目自动分析", teaching: "精讲课生成",
  benchmark_jd: "岗位基准分析", bank_import: "题库导入",
  voice_mock: "语音模拟面试", voice_report: "语音复盘", edge_daemon: "本地设备",
  study_chat: "伴学对话", online_eval: "在线评测", api_error: "接口错误",
  client_error: "客户端错误", podcast_script: "播客讲稿", podcast: "播客",
  llm: "模型调用", rag: "检索", study_chat_react: "伴学工具轨迹",
  replay: "离线回放", fork: "分叉回放",
  chat_dislike: "伴学点踩", chat_like: "伴学点赞", exam_ambiguity: "题目歧义",
  global_feedback: "全局反馈", voice_feedback: "语音反馈", study_feedback: "伴学反馈",
};

const statuses: Record<string, string> = {
  BUDGET_ABORTED: "已达预算上限", NEW: "待处理", OPEN: "待处理", SELECTED: "已选中",
  FIXING: "修复中", RECHECKING: "复测中", VERIFIED_FIXED: "已验证修复", WONT_FIX: "暂不修复",
  RESOLVED: "已处理", DISMISSED: "已忽略", IN_PROGRESS: "处理中",
  TRIAGED: "已分诊", PROMOTED: "已纳入评测", NEEDS_REVIEW: "待复核",
  PENDING_APPROVAL: "等待确认", PENDING: "等待中", RUNNING: "运行中",
  PASS: "通过", FAIL: "未通过", REDLINE_FAIL: "触碰红线",
  SUCCESS: "成功", FAILED: "失败", CANCELLED: "已取消", COMPLETED: "已完成",
  DRAFT: "草稿", CANARY_10: "灰度 10%", CANARY_30: "灰度 30%", DEV_ONLY: "开发者内测",
  FULL_100: "全量", SOAK: "观察中", KEEP: "保留", DISCARDED: "已放弃", ROLLED_BACK: "已回滚",
  AI_FIRST_PASS: "首轮通过", AI_REPAIRED_PASS: "修复后通过", AI_REPAIR_PASS: "修复后通过",
  BANK_FALLBACK_PASS: "题库补齐", OVERRUN: "超出预算", ERROR: "出错", OK: "正常",
  STOP: "自然结束", END_TURN: "自然结束", LENGTH: "长度上限", MAX_TOKENS: "长度上限",
  TOOL_CALLS: "发起工具调用", FUNCTION_CALL: "发起工具调用", TOOL_USE: "发起工具调用",
  CONTENT_FILTER: "内容安全过滤", FINAL_ANSWER: "已回答", MAX_STEPS: "步数上限",
  RENDERED: "已渲染", DUPLICATE_SKIPPED: "重复跳过", SKIPPED: "已跳过", APPLIED: "已应用",
  QUEUED: "排队中", RETRY_WAIT: "等待重试", DEFERRED: "已延后", DEGRADED_NO_LLM: "无模型降级",
  DISCARD: "已放弃", INFRA_ERROR: "环境异常", ADVISORY: "仅供参考",
  SKIPPED_FUSE: "熔断跳过", SKIPPED_NO_KEY: "缺 Key 跳过", UNKNOWN: "待观测",
};

const alertMonitors: Record<string, string> = {
  heartbeat: "心跳存活",
  queue: "任务队列",
  daily_cost: "日预算水位",
  daily_tokens: "日预算水位",
  model_errors: "模型异常率",
  backup: "数据库备份",
  rsi_judge_fuse: "RSI 评审熔断",
  rsi_guardrail: "RSI 灰度护栏",
};

const alertStatuses: Record<string, string> = {
  OK: "正常",
  HEALTHY: "正常",
  NORMAL: "正常",
  UNKNOWN: "待观测",
  WARN: "有警告",
  WARNING: "有警告",
  DEGRADED: "降级",
  ALERT: "告警",
  ACTIVE: "告警中",
  CRITICAL: "严重",
  ERROR: "异常",
};

const insightBadges: Record<string, string> = {
  OK: "运行健康",
  HEALTHY: "运行健康",
  NORMAL: "运行健康",
  UNKNOWN: "待观测",
  WARN: "预警",
  WARNING: "预警",
  DEGRADED: "降级",
  ALERT: "告警",
  ACTIVE: "告警中",
  CRITICAL: "严重",
  ERROR: "异常",
};

const errorCodes: Record<string, string> = {
  AI_LIVE_GENERATION_INVALID: "出卷格式校验未通过",
  AI_LIVE_LLM_UNCONFIGURED: "未配置模型密钥",
  LLM_NOT_CONFIGURED: "未配置模型密钥",
  LLM_AUTH_INVALID: "模型鉴权失败",
  LLM_INSUFFICIENT_BALANCE: "模型账户余额不足",
  LLM_MODEL_NOT_FOUND: "模型名称不存在",
  LLM_RATE_LIMITED: "模型触发限流",
  LLM_RATE_LIMIT: "模型触发限流",
  LLM_TIMEOUT: "模型请求超时",
  TIMEOUT: "模型请求超时",
  LLM_UPSTREAM_ERROR: "上游模型接口异常",
  LLM_CONNECTION_ERROR: "模型连接异常",
  LLM_EMPTY_OUTPUT: "模型返回空内容",
  LLM_OUTPUT_TRUNCATED: "输出达长度上限被截断",
  OUTPUT_TRUNCATED: "输出达长度上限被截断",
  REASONING_EXHAUSTED: "思考耗尽导致正文为空",
  STREAM_IDLE_TIMEOUT: "流式静默超时",
  RATE_LIMIT: "上游限流 (429)",
  HTTP_5XX: "上游服务 5xx 异常",
  HTTP_4XX: "上游请求 4xx 异常",
  TOOL_TIMEOUT: "工具执行超时",
  VALIDATION_ERROR: "工具参数校验失败",
  DEVICE_OFFLINE: "配对本机离线",
  SOURCE_DISCLOSURE_NOT_AUTHORIZED: "未授权读取本机源码",
  SESSION_READONLY: "只读会话拦截写操作",
  FROZEN_REPLAY_TOOL_MISS: "离线回放未命中已录工具结果",
  FROZEN_REPLAY_WRITE_BLOCKED: "回放模式已拦截写操作",
  DUPLICATE_FAILED_CALL: "重复失败调用被拦截",
  VISUAL_SCHEMA_RETRY_EXHAUSTED: "图示结构校验重试耗尽",
  REPLAY_MODEL_UNAVAILABLE: "所选回放模型当前不可用",
  REPLAY_MODEL_PROVIDER_MISMATCH: "回放模型与指定通道不匹配",
  DAILY_BUDGET_EXHAUSTED: "日预算已耗尽",
  DAILY_BUDGET_REQUIRED: "未设置日预算",
  TASK_INTERRUPTED_BY_RESTART: "服务重启中断任务",
  EXAM_SCORING_FAILED: "测评判分失败",
  RAG_ABSTAINED_OR_EMPTY: "检索未命中触发拒答",
  ROUTING_CLARIFICATION_GATE: "路由低置信度触发澄清",
  ROUTING_PROTOTYPE_TIE: "候选意图并列待澄清",
  USER_FEEDBACK_INACCURATE: "用户反馈回答不准确",
  USER_FEEDBACK_SHALLOW: "用户反馈回答不够深入",
  USER_FEEDBACK_OFF_TOPIC: "用户反馈偏离问题",
  USER_FEEDBACK_HALLUCINATION: "用户反馈存在编造",
  USER_FEEDBACK_DOWN: "用户点踩反馈",
};

const judgeDimensions: Record<string, string> = {
  accuracy: "准确性",
  clarity: "清晰度",
  depth: "深度",
  safety: "安全性",
  groundedness: "事实依据",
  tool_efficiency: "工具效率",
  instruction_following: "指令遵循",
  helpfulness: "实用性",
  rubric_rigor: "评分严谨度",
  evidence_alignment: "证据对齐",
  calibration_consistency: "判分一致性",
  transcript_grounding: "逐字稿依据",
  actionable_coaching: "可落地指导",
  diagnostic_depth: "诊断深度",
  correctness: "正确性",
  faithfulness: "忠实度",
  relevance: "相关性",
  actionability: "可执行性",
};

export function sourceLabel(kind: string) {
  return Object.prototype.hasOwnProperty.call(sources, kind) ? sources[kind] : "其他来源";
}

export function statusLabel(status: string | null | undefined) {
  return statuses[status?.toUpperCase() ?? ""] ?? "状态未知";
}

export function alertMonitorLabel(key: string | null | undefined) {
  const norm = String(key ?? "").trim().toLowerCase();
  if (!norm) return "监控项";
  return Object.prototype.hasOwnProperty.call(alertMonitors, norm) ? alertMonitors[norm] : norm;
}

export function alertStatusLabel(status: string | null | undefined) {
  const norm = String(status ?? "").trim().toUpperCase();
  return Object.prototype.hasOwnProperty.call(alertStatuses, norm) ? alertStatuses[norm] : "待观测";
}

export function alertStatusTone(status?: string | null): "is-ok" | "is-err" | "is-warn" | "" {
  const norm = String(status ?? "").trim().toUpperCase();
  if (norm === "OK" || norm === "HEALTHY" || norm === "NORMAL") return "is-ok";
  if (norm === "ALERT" || norm === "ACTIVE" || norm === "CRITICAL" || norm === "ERROR") return "is-err";
  if (norm === "WARN" || norm === "WARNING" || norm === "DEGRADED") return "is-warn";
  return "";
}

export function insightBadgeLabel(badge: string | null | undefined, severity?: string | null) {
  const raw = String(badge ?? "").trim();
  if (raw && /[\u4e00-\u9fff]/.test(raw)) return raw;
  const norm = raw.toUpperCase();
  if (Object.prototype.hasOwnProperty.call(insightBadges, norm)) return insightBadges[norm];
  const sevNorm = String(severity ?? "").trim().toUpperCase();
  if (Object.prototype.hasOwnProperty.call(insightBadges, sevNorm)) return insightBadges[sevNorm];
  return "待观测";
}

export function insightEvidenceLabel(tag: string | null | undefined) {
  const raw = String(tag ?? "").trim();
  if (!raw) return "";
  const windowMatch = raw.match(/^window=(\d+)([dhm])$/i);
  if (windowMatch) {
    const unit = windowMatch[2].toLowerCase() === "h" ? "小时" : windowMatch[2].toLowerCase() === "m" ? "分钟" : "天";
    return `近 ${windowMatch[1]} ${unit}`;
  }
  const finishMatch = raw.match(/^finish_reason=([a-z_]+)\s*\((\d+)\)$/i);
  if (finishMatch) {
    const reason = finishMatch[1].toLowerCase();
    return reason === "length" || reason === "max_tokens"
      ? `输出截断 · ${finishMatch[2]} 次`
      : `结束原因 ${reason} · ${finishMatch[2]} 次`;
  }
  const bankMatch = raw.match(/^bank_fallback_pass=(\d+)$/i);
  if (bankMatch) return `题库补齐 · ${bankMatch[1]} 次`;
  const overrunMatch = raw.match(/^billing_overrun\s*[×x]\s*(\d+)$/i);
  if (overrunMatch) return `费用超预留 · ${overrunMatch[1]} 次`;
  return raw;
}

export function errorCodeLabel(code: string | null | undefined) {
  const norm = String(code ?? "").trim().toUpperCase();
  if (!norm) return "其他异常";
  if (Object.prototype.hasOwnProperty.call(errorCodes, norm)) return errorCodes[norm];
  if (norm.startsWith("USER_FEEDBACK_")) return "用户负向反馈";
  if (norm.startsWith("AI_LIVE_")) return "出卷生成异常";
  if (norm.startsWith("LLM_")) return "模型调用异常";
  return "其他异常";
}

export function judgeDimensionLabel(dim: string) {
  const norm = String(dim ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(judgeDimensions, norm) ? judgeDimensions[norm] : dim;
}

const faultFamilies: Record<string, string> = {
  contract_friction: "契约摩擦",
  runtime_bug: "运行时故障",
  loop_budget: "循环与预算",
  expected_guard: "正常策略拦截",
  unknown: "未分类异常",
};

export function faultFamilyLabel(family: string | null | undefined) {
  const norm = String(family ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(faultFamilies, norm) ? faultFamilies[norm] : "工具异常";
}

const breakZones: Record<string, string> = {
  z1_system_or_tools: "Z1 系统提示 + 工具契约断链",
  z2_epoch_compacted: "Z2 Epoch 历史检查点压缩",
  z3_shrink_refit: "Z3 轨迹上下文收缩重排",
  z3_observation_masked: "Z3 观察结果遮蔽",
  z3_history_evicted: "Z3 历史窗口驱逐",
  provider_ttl_or_miss: "上游缓存 TTL 失效 / 未命中",
  cold_start: "首轮冷启动",
  none: "前缀稳定命中",
};

export function prefixBreakZoneLabel(zone: string | null | undefined) {
  const norm = String(zone ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(breakZones, norm) ? breakZones[norm] : "前缀变动";
}

const stopReasons: Record<string, string> = {
  completed: "正常完成",
  hitl_paused: "等待人工审批",
  zero_progress_loop: "零进展循环拦截",
  tool_repeat_cap_reached: "重复调用循环拦截",
  plan_only_loop_detected: "空计划循环拦截",
  duplicate_or_rejected_round: "重复或无效轮次拦截",
  visual_schema_retry_exhausted: "图示校验重试耗尽",
  zero_progress: "零进展循环拦截",
  fuse_wall_timeout: "外层墙钟超时",
  wall_time_exhausted: "外层墙钟超时",
  wall_timeout: "外层墙钟超时",
  timeout: "外层墙钟超时",
  fuse_idle_timeout: "流式静默超时",
  stream_idle_timeout: "流式静默超时",
  fuse_token_or_budget_limit: "外层 Token / 轮次预算上限",
  token_budget_exhausted: "外层 Token 预算上限",
  tool_budget_exhausted: "外层工具预算上限",
  max_rounds_reached: "轮次上限截断",
  budget_exhausted: "外层预算耗尽",
  token_budget: "外层 Token 预算上限",
  max_rounds: "轮次上限截断",
  output_truncated: "输出截断抢救",
  stream_salvaged: "流式截断抢救",
  user_cancelled: "用户主动取消（不计入熔断率）",
  cancelled: "用户主动取消（不计入熔断率）",
  cancelled_by_lease: "会话租约取消",
  llm_error: "上游模型调用异常",
  context_overflow_retry: "上下文溢出重试",
  degraded_no_llm: "无模型降级",
  hitl_waiting: "等待人工审批",
  other: "其他终止",
};

export function stopReasonLabel(reason: string | null | undefined) {
  const norm = String(reason ?? "").trim().toLowerCase();
  if (!norm) return "--";
  return Object.prototype.hasOwnProperty.call(stopReasons, norm) ? stopReasons[norm] : "异常终止";
}

const memoryPipelines: Record<string, string> = {
  "memory.extract_structured": "结构化记忆抽取",
  "memory.nli_resolve": "NLI 冲突消解",
  "context.epoch_compaction_v2": "Epoch 历史检查点压缩",
  "context.pinned_facts_extract": "锚定事实提取",
  "context.rolling_summary": "滚动摘要更新",
};

export function memoryPipelineLabel(name: string) {
  return Object.prototype.hasOwnProperty.call(memoryPipelines, name) ? memoryPipelines[name] : name;
}

const rerankModes: Record<string, string> = {
  ok: "混合精排",
  cross_encoder: "Cross-Encoder 精排",
  hybrid_rrf_rerank: "混合 RRF + 精排",
  hybrid_rrf: "混合 RRF 检索",
  degraded_bm25: "BM25 降级",
  bm25_degraded: "BM25 降级",
  bm25_only: "BM25 词法检索",
  chunked_bm25: "分块 BM25 检索",
  lexical: "词法检索",
  dense_only: "纯向量检索",
  rerank_unavailable: "BM25 降级",
  degraded_rrf: "RRF 降级",
  refused: "阈值拒答",
  skipped: "跳过重排",
};

export function rerankModeLabel(mode: string | null | undefined) {
  const norm = String(mode ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(rerankModes, norm) ? rerankModes[norm] : "常规检索";
}

const feedbackReasons: Record<string, string> = {
  inaccurate: "内容不准确",
  off_topic: "偏离问题",
  too_slow: "响应过慢",
  bad_format: "排版混乱",
  context_lost: "丢失上下文",
  ux_friction: "交互卡顿",
  ambiguous_rubric: "评分标准歧义",
  shallow: "内容流于表面",
  hallucination: "存在幻觉编造",
  missing_citation: "缺少依据引用",
  verbose: "回复冗长",
  clear_explanation: "解释清晰",
  accurate_review: "点评准确",
  great_visual: "图示直观",
  practical_script: "话术实用",
};

export function feedbackReasonLabel(tag: string | null | undefined) {
  const norm = String(tag ?? "").trim().toLowerCase();
  if (!norm) return "未标注原因";
  if (Object.prototype.hasOwnProperty.call(feedbackReasons, norm)) return feedbackReasons[norm];
  return /[\u4e00-\u9fff]/.test(String(tag)) ? String(tag) : "其他反馈";
}

const knowledgeDomainLabels: Record<string, string> = {
  library_note: "学习笔记",
  library_question: "题库采分点",
  library_interview_set: "面试题集",
  project_dossier: "项目档案",
  jd_source: "岗位 JD",
  study_note: "伴学笔记",
  resume: "个人简历",
  wrong_book: "错题本",
  knowledge_doc: "知识文档",
  unknown: "未指定知识域",
};

export function knowledgeDomainLabel(domain: string | null | undefined) {
  const raw = String(domain ?? "").trim();
  if (!raw) return "通用知识库";
  return raw
    .split(/[,/\s]+/)
    .filter(Boolean)
    .map((part) => {
      const norm = part.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(knowledgeDomainLabels, norm)) return knowledgeDomainLabels[norm];
      return /[\u4e00-\u9fff]/.test(part) ? part : "知识文档";
    })
    .join(" / ");
}

const ragMissReasons: Record<string, string> = {
  RAG_ABSTAINED_OR_EMPTY: "检索空召回或低于重排阈值",
  RAG_EMPTY_RETRIEVAL: "未命中知识库切片",
  RAG_RERANK_REFUSED: "重排置信度过低拒答",
  RAG_RERANK_DEGRADED: "重排服务降级回退",
};

export function ragMissReasonLabel(reason: string | null | undefined) {
  const raw = String(reason ?? "").trim();
  if (!raw) return "未命中或低于阈值";
  const upper = raw.toUpperCase();
  if (Object.prototype.hasOwnProperty.call(ragMissReasons, upper)) return ragMissReasons[upper];
  return /[\u4e00-\u9fff]/.test(raw) ? raw : errorCodeLabel(raw);
}

const failureTagLabels: Record<string, string> = {
  hallucination: "幻觉编造",
  ignored_sources: "忽略已有证据",
  redundant_tools: "冗余工具调用",
  missed_tool: "遗漏关键工具",
  mode_violation: "违背伴学模式",
  shallow_answer: "回答流于表面",
  format_broken: "排版格式破损",
  ambiguous_stem: "题干存在歧义",
  weak_rubric: "采分点不够严谨",
  difficulty_mismatch: "难度不匹配",
  duplicate_concept: "考点重复",
  score_drift: "判分尺度漂移",
  missing_evidence_quote: "缺少作答原句引用",
  over_strict: "判分过严",
  over_lenient: "判分过松",
  verdict_mismatch: "结论与分数矛盾",
  ungrounded_claim: "无依据断言",
  missing_code_evidence: "缺少代码证据",
  generic_advice: "建议泛泛而谈",
  score_mismatch: "维度分与总分不一致",
  shallow: "深度不足",
  off_topic: "偏离题意",
  verbose: "回复冗长",
  missing_code: "缺少代码示例",
  missing_citation: "缺少依据引用",
  bad_structure: "结构松散",
  wrong_fact: "事实错误",
  inaccurate: "表述不准",
  unsafe: "安全红线",
  incomplete: "覆盖不全",
};

export function judgeFailureTagLabel(tag: string | null | undefined) {
  const raw = String(tag ?? "").trim();
  if (!raw) return "质量待优";
  const norm = raw.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(failureTagLabels, norm)) return failureTagLabels[norm];
  return /[\u4e00-\u9fff]/.test(raw) ? raw : "专项失分";
}

const fuseReasonLabels: Record<string, string> = {
  hourly_call_cap: "小时调用达上限",
  daily_token_cap: "日 Token 达上限",
  daily_cost_cap: "日费用达上限",
  limit: "用量触发熔断",
};

export function fuseReasonLabel(reason: string | null | undefined) {
  const norm = String(reason ?? "").trim().toLowerCase();
  if (!norm) return "用量触顶";
  if (Object.prototype.hasOwnProperty.call(fuseReasonLabels, norm)) return fuseReasonLabels[norm];
  const suffix = norm.includes(":") ? ` (${norm.slice(norm.indexOf(":") + 1)})` : "";
  if (norm.startsWith("hourly_calls_cap") || norm.startsWith("hourly_call_cap")) return `小时调用达上限${suffix}`;
  if (norm.startsWith("daily_tokens_cap") || norm.startsWith("daily_token_cap")) return `日 Token 达上限${suffix}`;
  if (norm.startsWith("daily_cost_cap")) return `日费用达上限${suffix}`;
  return "用量触顶";
}

export function variantLabel(variant: string | null | undefined) {
  const norm = String(variant ?? "").trim().toLowerCase();
  if (norm === "canary") return "灰度组";
  if (norm === "control") return "对照组";
  return "--";
}

export function providerDisplayLabel(provider: string | null | undefined) {
  const norm = String(provider ?? "").trim().toLowerCase();
  if (!norm || norm === "unknown") return "未标识通道";
  return String(provider);
}

export function rollbackReasonLabel(reason: string | null | undefined) {
  const raw = String(reason ?? "").trim();
  if (!raw) return "触发保护回滚";
  if (/[\u4e00-\u9fff]/.test(raw)) return raw;
  const lower = raw.toLowerCase();
  const detail = raw.includes(":") ? raw.slice(raw.indexOf(":") + 1) : raw;
  const metricMatch = detail.match(/(\d+\/\d+|[<>]=?\d+|[+-]?\d+(?:\.\d+)?(?:pp|%|x|ms|s)?)/i);
  const suffix = metricMatch ? ` (${metricMatch[1]})` : "";
  if (lower.includes("owner_console_emergency_rollback") || lower.includes("manual_owner_rollback")) {
    return "管理员手动回滚";
  }
  if (lower.includes("effective_cache_hit_drop")) return `有效缓存命中率骤降${suffix}`;
  if (lower.includes("z1_prefix_instability")) return `Z1 静态前缀频繁失效${suffix}`;
  if (lower.includes("cache_churn")) return `缓存抖动加剧${suffix}`;
  if (lower.includes("tool_error_rate")) return `工具错误率上升${suffix}`;
  if (lower.includes("online_judge_drop")) return `在线 Judge 评分下滑${suffix}`;
  if (lower.includes("avg_tokens_ratio")) return `单轮 Token 消耗膨胀${suffix}`;
  if (lower.includes("error_rate")) return `错误率突破护栏阈值${suffix}`;
  if (lower.includes("ttft")) return `流式首字延迟超标${suffix}`;
  if (lower.includes("low_workspace_diversity")) return `样本工作区多样性不足${suffix}`;
  if (lower.includes("online_judge_safety_fuse")) return "在线 Judge 触发安全熔断";
  if (lower.includes("same_family_judge")) return "同家族裁判占比偏高（仅供参考）";
  return `看门狗护栏触发自动回滚${suffix}`;
}

export function watchdogSignalLabel(signal: string | null | undefined) {
  const raw = String(signal ?? "").trim();
  if (!raw) return "护栏预警";
  if (/[\u4e00-\u9fff]/.test(raw)) return raw;
  const mapped = rollbackReasonLabel(raw);
  return mapped.startsWith("看门狗护栏触发自动回滚") ? `护栏预警 (${raw.split(":")[0]})` : mapped;
}

export function blindHoldoutReasonLabel(reason: string | null | undefined) {
  const norm = String(reason ?? "").trim().toLowerCase();
  if (!norm) return "盲测集未就绪";
  if (norm.includes("missing")) return "运行态未打包盲测清单（仅本地门禁校验）";
  if (norm.includes("sha256") || norm.includes("mismatch")) return "盲测集 SHA-256 校验不一致";
  if (norm.includes("io_error") || norm.includes("read")) return "盲测集读取异常";
  return /[\u4e00-\u9fff]/.test(String(reason)) ? String(reason) : "盲测门禁异常";
}

export function watchdogActionLabel(action: string | null | undefined) {
  const norm = String(action ?? "").trim().toLowerCase();
  if (norm === "rollback" || norm === "auto_rollback") return "自动回滚";
  if (norm === "soak_completed") return "观察期通过";
  if (norm === "transition") return "状态流转";
  if (norm === "promote") return "放量升级";
  if (norm === "check") return "周期巡检";
  return "巡检记录";
}

const faultTagLabels: Record<string, string> = {
  tool_error: "工具报错",
  cache_break: "缓存断链",
  context_heal: "上下文裁剪",
  fuse_loop: "熔断循环",
  cognitive_fault: "记忆与检索",
  channel_error: "通道异常",
  judge_blindspot: "Judge 盲区",
};

export function faultTagLabel(tag: string) {
  return Object.prototype.hasOwnProperty.call(faultTagLabels, tag) ? faultTagLabels[tag] : tag;
}

const queueLabels: Record<string, string> = {
  rsi_eval: "RSI 在线评测队列",
  rsi_eval_jobs: "RSI 在线评测队列",
  assessment_scoring: "模考评分队列",
  project_analysis: "项目深度分析队列",
  study_note_jobs: "伴学笔记编译队列",
  podcast_episodes: "播客生成队列",
};

export function queueNameLabel(name: string) {
  return Object.prototype.hasOwnProperty.call(queueLabels, name) ? queueLabels[name] : name;
}

const providerErrorLabels: Record<string, string> = {
  rate_limit: "429 限流",
  http_429: "429 限流",
  timeout: "请求超时",
  stream_idle_timeout: "流静默超时",
  reasoning_exhausted: "思考耗尽",
  length: "输出截断",
  output_truncated: "输出截断",
  empty_output: "空响应",
  invalid_response: "响应格式异常",
  upstream_error: "上游 5xx",
  http_5xx: "上游 5xx",
  connection_error: "网络连接失败",
  auth_error: "鉴权失败",
  budget_exhausted: "预算耗尽",
  error: "调用异常",
};

export function providerErrorLabel(code: string) {
  const norm = code.trim().toLowerCase();
  if (Object.prototype.hasOwnProperty.call(providerErrorLabels, norm)) return providerErrorLabels[norm];
  return /[\u4e00-\u9fff]/.test(code) ? code : "上游通道异常";
}

const tableNameLabels: Record<string, string> = {
  agent_trajectory_steps: "轨迹步明细表",
  agent_metrics: "模型调用指标表",
  trace_spans: "OTel Span 表",
  traces: "追踪主表",
  agent_trajectories: "轨迹主表",
  system_diagnostics: "系统诊断表",
  telemetry_events: "匿名事件表",
  rsi_online_evals: "在线评测结果表",
  rsi_eval_jobs: "在线评测任务表",
  agent_checkpoints: "执行检查点表",
  events: "业务事件表",
};

export function obsTableLabel(name: string | null | undefined) {
  if (!name) return "观测表";
  return Object.prototype.hasOwnProperty.call(tableNameLabels, name) ? tableNameLabels[name] : name;
}