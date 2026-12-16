/** Presentation labels only. Replay payloads, filters and exports keep their original values. */
const sources: Record<string, string> = {
  exam_generation: "出卷", exam_scoring: "测评评分", assessment_scoring: "测评评分",
  voice_mock: "语音模拟面试", voice_report: "语音复盘", edge_daemon: "本地设备",
  study_chat: "伴学对话", online_eval: "在线评测", api_error: "接口错误",
  client_error: "客户端错误", podcast_script: "播客讲稿", podcast: "播客",
  llm: "模型调用", rag: "检索", study_chat_react: "伴学工具轨迹",
  replay: "离线回放", fork: "分叉回放",
};

const statuses: Record<string, string> = {
  BUDGET_ABORTED: "已达预算上限", NEW: "待处理", RESOLVED: "已处理", DISMISSED: "已忽略", IN_PROGRESS: "处理中",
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

export function sourceLabel(kind: string) {
  return Object.prototype.hasOwnProperty.call(sources, kind) ? sources[kind] : "其他来源";
}

export function statusLabel(status: string | null | undefined) {
  return statuses[status?.toUpperCase() ?? ""] ?? "状态未知";
}