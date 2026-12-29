/** Presentation labels only. Replay payloads, filters and exports keep their original values. */
const sources: Record<string, string> = {
  exam_generation: "出卷", exam_scoring: "测评评分", assessment_scoring: "测评评分",
  voice_mock: "语音模拟面试", voice_report: "语音复盘", edge_daemon: "本地设备",
  study_chat: "伴学对话", online_eval: "在线评测", api_error: "接口错误",
  client_error: "客户端错误", podcast_script: "播客讲稿", podcast: "播客",
  llm: "模型调用", rag: "检索", study_chat_react: "伴学工具轨迹",
  replay: "离线回放", fork: "分叉回放",
  chat_dislike: "伴学点踩", exam_ambiguity: "题目歧义",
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
  STOP: "自然结束", LENGTH: "长度上限", FINAL_ANSWER: "已回答", MAX_STEPS: "步数上限",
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

const judgeSources: Record<string, string> = {
  server_fallback: "服务端默认配置",
  dedicated_env: "独立环境变量",
  env_judge: "独立环境变量",
  workspace_byok: "工作区配置",
  env: "环境变量",
  none: "未配置",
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
  if (norm === "ALERT" || norm === "CRITICAL" || norm === "ERROR") return "is-err";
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

export function judgeSourceLabel(source: string | null | undefined) {
  const norm = String(source ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(judgeSources, norm) ? judgeSources[norm] : "服务端配置";
}

export function judgeDimensionLabel(dim: string) {
  const norm = String(dim ?? "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(judgeDimensions, norm) ? judgeDimensions[norm] : dim;
}