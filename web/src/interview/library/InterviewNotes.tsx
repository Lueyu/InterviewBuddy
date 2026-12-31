import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChevronDown, Flame, MessageSquare, Sparkles, ThumbsDown } from "lucide-react";
import { api, type BackgroundTaskItem } from "../../api/client";
import { SkeletonRows } from "../kit/MotionFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useIsMobile } from "../mobile/useMobileViewport";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import {
  ButtonLink,
  chatLink,
  chatPromptLink,
  dateText,
  Icon,
  matches,
  PageTitle,
  QueryState,
  reveal,
  usePanelOrigin,
  Row,
  Search,
  type Items,
  useAction,
  useRead,
} from "./ui";

export type AdmittedCurationItem = {
  id: number;
  question_id?: number;
  short_code?: string;
  title: string;
  topic?: string;
  skill?: string | null;
  original_title?: string;
  qtype?: string;
  difficulty?: number;
  company?: string | null;
  role?: string | null;
  tags?: string[];
  trace_id: number;
  task_id?: string | null;
  ai_action: "ADMIT" | "ADAPT" | string;
  confidence?: number | null;
  decision_source?: "llm" | "exact_duplicate" | "legacy";
  ai_rationale?: string | null;
  matched_project?: string | null;
  adapted_prompt?: string | null;
  answer_markdown?: string | null;
  explicit_reward?: number;
  created_at?: string | null;
};

export type FilteredCurationItem = {
  trace_id: number;
  task_id?: string | null;
  source_kind?: string | null;
  title: string;
  raw_question?: Record<string, unknown>;
  ai_action: string;
  confidence?: number | null;
  decision_source?: "llm" | "exact_duplicate" | "legacy";
  ai_rationale?: string | null;
  explicit_reward?: number;
  created_at?: string | null;
};

export type AdmittedCurationPayload = {
  items: AdmittedCurationItem[];
  total?: number;
};

export type FilteredCurationPayload = {
  items: FilteredCurationItem[];
  total?: number;
  window_days?: number;
};

export type InterviewSet = {
  id: string;
  import_id: number;
  title: string;
  project_name: string;
  questions?: { id?: number; item_id: number; title: string }[];
};

type PendingBatchItem = {
  id: number;
  title: string;
  status?: string;
  suggested_skill_key?: string | null;
  draft_answer?: string | null;
  company?: string | null;
};

export type PendingBatchDetail = {
  id: number;
  short_code: string;
  status: string;
  meta?: { company?: string; level?: string; source?: string } | null;
  items?: PendingBatchItem[];
};

function formatConfidence(confidence?: number | null): string | null {
  if (typeof confidence !== "number" || !Number.isFinite(confidence)) return null;
  const pct = confidence <= 1 ? Math.round(confidence * 100) : Math.round(confidence);
  return `${Math.max(0, Math.min(100, pct))}%`;
}

function actionLabel(action: string): string {
  if (action === "ADAPT") return "结合经历改写";
  if (action === "ADMIT") return "自动收录";
  return "找回收录";
}

const sourceLabels: Record<string, string> = {
  text: "粘贴文本", file: "文件", url: "网页", chat: "对话",
};

type ImportReceipt = Partial<BackgroundTaskItem> & { id: string; kind: string };

function AsyncImportModal({
  onClose,
  onSubmitted,
}: {
  onClose: () => void;
  onSubmitted: (task: ImportReceipt) => void;
}) {
  const [pastedText, setPastedText] = useState("");
  const [url, setUrl] = useState("");
  const [company, setCompany] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [fileError, setFileError] = useState("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const action = useAction();

  const canSubmit = !fileError && Boolean(pastedText.trim() || url.trim() || files.length > 0) && files.length <= 12;

  function addFiles(list: FileList | null) {
    if (!list || list.length === 0) return;
    const next = [...files, ...Array.from(list)];
    if (next.length > 12 || next.reduce((sum, file) => sum + file.size, 0) > 24 * 1024 * 1024) {
      setFileError("本次选择未添加。一次最多 12 个文件，总计不超过 24 MB。");
    } else if (next.some((file) => !file.size || file.size > 12 * 1024 * 1024 ||
        !/\.(pdf|docx|md|markdown|txt|png|jpe?g|webp)$/i.test(file.name))) {
      setFileError("本次选择未添加。请检查格式、空文件及单文件 12 MB 上限。");
    } else {
      setFileError("");
      setFiles(next);
    }
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit || action.busy) return;
    void action.run(async () => {
      let task: ImportReceipt;
      if (files.length > 0) {
        const form = new FormData();
        if (pastedText.trim()) form.set("pasted_text", pastedText.trim());
        if (url.trim()) form.set("url", url.trim());
        if (company.trim()) form.set("company", company.trim());
        form.set("source_kind", "file");
        files.forEach((file) => form.append("files", file));
        task = await api.upload<ImportReceipt>("/tasks/import-interview-notes", form);
      } else {
        task = await api.post<ImportReceipt>("/tasks/import-interview-notes", {
          pasted_text: pastedText.trim(),
          url: url.trim() || undefined,
          company: company.trim() || undefined,
          source_kind: url.trim() && !pastedText.trim() ? "url" : "text",
        });
      }
      if (!task?.id || task.kind !== "import_interview_notes") throw new Error("未收到面经导入任务，请查看任务中心后重试。");
      onSubmitted(task);
    });
  }

  return (
    <section
      className="ial-inset cp-async-import-panel"
      role="region"
      aria-label="异步导入面经"
      data-testid="async-import-modal"
      ref={reveal}
    >
      <div className="cp-async-import-head">
        <div>
          <h3>异步导入面经</h3>
          <p className="ial-muted">
            模型会结合项目摘要、求职目标和岗位要求筛选面试题。请先去除隐私信息，每次最多 40 题。
          </p>
        </div>
        <button type="button" className="ial-button" disabled={action.busy} onClick={onClose}>
          关闭
        </button>
      </div>

      <form className="ial-form" onSubmit={handleSubmit}>
        <div
          className={`cp-import-dropzone${dragging ? " is-dragging" : ""}`}
          data-testid="import-notes-dropzone"
          role="button"
          tabIndex={0}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              fileInputRef.current?.click();
            }
          }}
          onClick={() => fileInputRef.current?.click()}
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            addFiles(event.dataTransfer.files);
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            multiple
            hidden
            data-testid="import-notes-file-input"
            aria-label="上传面经文件"
            accept=".pdf,.docx,.md,.markdown,.txt,.jpg,.jpeg,.png,.webp"
            onClick={(event) => event.stopPropagation()}
            onChange={(event) => {
              addFiles(event.target.files);
              event.target.value = "";
            }}
          />
          <strong>选择或拖入面经文件</strong>
          <small>PDF、DOCX、Markdown、文本或截图。最多 12 份，单份 12 MB，合计 24 MB。</small>
        </div>
        {fileError && (
          <div role="alert">
            {fileError} <button type="button" className="ial-button" onClick={() => setFileError("")}>关闭提示</button>
          </div>
        )}
        {files.map((file, idx) => (
          <div className="cp-import-picked" key={`${file.name}-${idx}`}>
            <span>{file.name}</span>
            <button
              type="button"
              className="ial-button"
              aria-label={`移除 ${file.name}`}
              disabled={action.busy}
              onClick={() => { setFiles(files.filter((_, i) => i !== idx)); setFileError(""); }}
            >移除</button>
          </div>
        ))}

        <div className="ial-fields">
          <label>
            面经链接（可选）
            <input
              type="url"
              aria-label="面经链接"
              data-testid="import-notes-url"
              placeholder="公开面经文章链接"
              maxLength={2048}
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </label>
          <label>
            来源公司 / 场次（可选）
            <input
              aria-label="来源公司"
              placeholder="例如：字节跳动 AI Lab 一面"
              maxLength={80}
              value={company}
              onChange={(event) => setCompany(event.target.value)}
            />
          </label>
        </div>

        <label>
          粘贴面经原文（可选）
          <textarea
            aria-label="面经原文"
            data-testid="import-notes-text"
            rows={5}
            maxLength={60000}
            value={pastedText}
            onChange={(event) => setPastedText(event.target.value)}
            placeholder="直接粘贴牛客 / 小红书 / 个人复盘面经题目，支持多题混合文本…"
          />
        </label>

        <QueryState error={action.error} errorDetail={action.errorDetail} />

        <div className="ial-actions">
          <button
            type="submit"
            className="ial-button ial-primary"
            data-testid="import-notes-submit"
            disabled={action.busy || !canSubmit}
          >
            {action.busy ? "提交中…" : "加入后台异步解析"}
          </button>
          <button type="button" className="ial-button" disabled={action.busy} onClick={onClose}>
            取消
          </button>
        </div>
      </form>
    </section>
  );
}

export default function InterviewNotes({ embedded = false }: { embedded?: boolean } = {}) {
  const [params, setParams] = useSearchParams();
  const taskCenter = useTaskCenter();
  const isMobile = useIsMobile();

  const [query, setQuery] = useState("");
  const [actionFilter, setActionFilter] = useState("all");
  const [importOpen, setImportOpen] = useState(() => params.get("import") === "1");
  const [filteredOpen, setFilteredOpen] = useState(false);
  const { origin, restore } = usePanelOrigin();
  const [selectedSet, setSelectedSet] = useState<InterviewSet>();
  const [toast, setToast] = useState("");
  const pending = useRef(new Set<string>());
  const [lastImport, setLastImport] = useState<string>();

  const rawBatchParam = params.get("batch");
  const parsedBatchId = rawBatchParam && /^\d+$/.test(rawBatchParam) ? Number(rawBatchParam) : 0;
  const activeBatchId = parsedBatchId > 0 ? parsedBatchId : null;
  const [batchDetail, setBatchDetail] = useState<PendingBatchDetail | null>(null);
  const [batchLoading, setBatchLoading] = useState(false);
  const [batchError, setBatchError] = useState("");
  const [batchItemBusyId, setBatchItemBusyId] = useState<number | null>(null);
  const batchAction = useAction();

  const feedbackAction = useAction();
  const admitted = useRead<AdmittedCurationPayload>("/bank/curation/admitted");
  const filtered = useRead<FilteredCurationPayload>("/bank/curation/filtered");
  const sets = useRead<Items<InterviewSet>>("/bank/interview-sets");

  const reloadAdmitted = admitted.reload;
  const reloadFiltered = filtered.reload;

  useEffect(() => {
    if (activeBatchId == null) {
      setBatchDetail(null);
      setBatchError("");
      setBatchLoading(false);
      return;
    }
    let cancelled = false;
    setBatchLoading(true);
    setBatchError("");
    void api
      .get<PendingBatchDetail>(`/bank/imports/${activeBatchId}`)
      .then((res) => {
        if (!cancelled) setBatchDetail(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setBatchDetail(null);
          setBatchError(err instanceof Error ? err.message : "无法加载该待审批次，可能已处理或不存在。");
        }
      })
      .finally(() => {
        if (!cancelled) setBatchLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeBatchId]);
  useEffect(() => {
    for (const task of taskCenter.tasks) {
      if (task.kind !== "import_interview_notes") continue;
      if (task.status === "running" || task.status === "queued") {
        pending.current.add(task.id);
        continue;
      }
      if (!pending.current.delete(task.id)) continue;
      if (task.status === "completed") {
        reloadAdmitted();
        reloadFiltered();
      }
      if (task.id === lastImport) {
        setToast(task.status === "completed" ? task.stage :
          task.status === "cancelled" ? "面经导入已取消" : task.error_detail?.message || "导入失败，请检查材料后重新提交。");
      }
    }
  }, [taskCenter.tasks, lastImport, reloadAdmitted, reloadFiltered]);

  const showImportModal = importOpen || params.get("import") === "1";

  const admittedItems = (admitted.data?.items ?? []).filter(
    (item) =>
      (actionFilter === "all" || (actionFilter === "ADMIT" ? item.ai_action !== "ADAPT" : item.ai_action === actionFilter)) &&
      matches(
        query,
        item.title,
        item.original_title,
        item.skill,
        item.topic,
        item.company,
        item.matched_project,
        item.ai_rationale,
      ),
  );

  const filteredItems = (filtered.data?.items ?? []).filter(
    (item) =>
      matches(query, item.title, item.ai_rationale, item.source_kind),
  );

  const interviewSets = (sets.data?.items ?? []).filter((item) =>
    matches(query, item.title, item.project_name),
  );

  function closeBatchReview() {
    setBatchDetail(null);
    setBatchError("");
    if (params.has("batch")) {
      const next = new URLSearchParams(params);
      next.delete("batch");
      setParams(next, { replace: true });
    }
  }

  async function reloadActiveBatch(batchId: number) {
    try {
      const refreshed = await api.get<PendingBatchDetail>(`/bank/imports/${batchId}`);
      setBatchDetail(refreshed);
    } catch {
      /* keep current view on refresh failure */
    }
  }

  function handleApproveBatchItem(batchId: number, itemId: number) {
    if (batchItemBusyId !== null) return;
    setBatchItemBusyId(itemId);
    void batchAction.run(async () => {
      try {
        await api.post(`/bank/imports/${batchId}/approve`, { item_ids: [itemId] });
        setToast("已审核收录该待审题目至私有题库。");
        await reloadActiveBatch(batchId);
        admitted.reload();
      } finally {
        setBatchItemBusyId(null);
      }
    });
  }

  function handleRejectBatchItem(batchId: number, itemId: number) {
    if (batchItemBusyId !== null) return;
    setBatchItemBusyId(itemId);
    void batchAction.run(async () => {
      try {
        await api.post(`/bank/imports/${batchId}/items/${itemId}/reject`, {});
        setToast("已驳回该待审题目。");
        await reloadActiveBatch(batchId);
      } finally {
        setBatchItemBusyId(null);
      }
    });
  }

  function openImport() {
    setImportOpen(true);
    setSelectedSet(undefined);
  }

  function closeImport() {
    setImportOpen(false);
    if (params.has("import")) {
      const next = new URLSearchParams(params);
      next.delete("import");
      setParams(next, { replace: true });
    }
  }

  function handleImportSubmitted(task: ImportReceipt) {
    pending.current.add(task.id);
    setLastImport(task.id);
    taskCenter.trackTask(task);
    closeImport();
    setToast("已加入后台异步解析 · 进度实时同步至右上角任务与消息中心");
    void taskCenter.refresh();
  }

  function handleDismiss(item: AdmittedCurationItem) {
    void feedbackAction.run(async () => {
      await api.post(`/bank/curation/${item.trace_id}/feedback`, { action: "dismiss" });
      setLastImport(undefined);
      setToast("已标记为「不适合我」，30 天内可从过滤池找回。");
      filtered.reload();
      admitted.reload();
    });
  }

  function handleSalvage(item: FilteredCurationItem) {
    void feedbackAction.run(async () => {
      await api.post(`/bank/curation/${item.trace_id}/feedback`, { action: "salvage" });
      setLastImport(undefined);
      setToast("已找回，题目已加入面经素材库。");
      admitted.reload();
      filtered.reload();
    });
  }

  const importButton = (
    <button type="button" className="ial-button ial-primary cp-notes-import-btn" data-testid="open-async-import" onClick={openImport}>
      <Icon name="paperclip" />导入面经
    </button>
  );

  return (
    <>
      {embedded ? (
        !isMobile && (
          <div className="cp-embedded-section-head">
            <p className="ial-muted">AI 会结合你的经历筛选和改写真题。移除的题目可在 30 天内找回。</p>
            {importButton}
          </div>
        )
      ) : (
        <PageTitle title="面经素材库" intro="AI 会结合你的经历筛选和改写真题。移除的题目可在 30 天内找回。">{importButton}</PageTitle>
      )}

      {toast && (
        <div className="cp-status-toast cp-status-toast-row" role="status" data-testid="curation-toast">
          <span>{toast}</span>
          <button
            type="button"
            className="ial-button"
            onClick={() => taskCenter.openDrawer("all", lastImport ?? null)}
          >
            查看任务中心
          </button>
        </div>
      )}

      {showImportModal && (
        <AsyncImportModal onClose={closeImport} onSubmitted={handleImportSubmitted} />
      )}

      {activeBatchId !== null && (
        <section
          className="ial-panel ial-open"
          ref={reveal}
          data-testid="pending-batch-panel"
          data-batch-id={activeBatchId}
          aria-label="待审核面经批次"
        >
          <div className="ial-toolbar">
            <div>
              <h3>
                {batchDetail
                  ? `待审核面经批次 · ${batchDetail.short_code}`
                  : `待审核面经批次 #${activeBatchId}`}
              </h3>
              {batchDetail?.meta && (batchDetail.meta.company || batchDetail.meta.level) ? (
                <small className="ial-muted">
                  {[batchDetail.meta.company, batchDetail.meta.level].filter(Boolean).join(" · ")}
                </small>
              ) : null}
            </div>
            <span className="ial-spacer" />
            <button type="button" className="ial-button" onClick={closeBatchReview}>
              关闭批次
            </button>
          </div>

          <QueryState error={batchAction.error} errorDetail={batchAction.errorDetail} />
          {batchLoading ? (
            <SkeletonRows rows={3} label="正在加载待审核面经批次…" />
          ) : batchError ? (
            <p className="ial-muted" role="alert">{batchError}</p>
          ) : batchDetail ? (
            (batchDetail.items ?? []).length === 0 ? (
              <p className="ial-muted">该批次暂无待审核题目。</p>
            ) : (
              <ul className="cp-curation-list">
                {(batchDetail.items ?? []).map((item) => {
                  const isDraft = !item.status || item.status === "DRAFT";
                  const isBusy = batchItemBusyId === item.id;
                  return (
                    <li
                      key={item.id}
                      className="cp-curation-card"
                      data-testid={`pending-batch-item-${item.id}`}
                    >
                      <header className="cp-curation-head">
                        <div className="cp-curation-title-wrap">
                          <h4>{item.title}</h4>
                          <div className="cp-curation-meta">
                            <span>
                              {isDraft
                                ? "待审核"
                                : item.status === "APPROVED"
                                  ? "已收录"
                                  : item.status === "REJECTED"
                                    ? "已驳回"
                                    : item.status === "MERGED"
                                      ? "已合并"
                                      : item.status}
                            </span>
                            {item.company ? <span>{item.company}</span> : null}
                          </div>
                        </div>
                      </header>
                      {isDraft && (
                        <div className="cp-curation-actions">
                          <button
                            type="button"
                            className="ial-button ial-primary"
                            data-testid={`pending-batch-approve-${item.id}`}
                            disabled={isBusy || batchAction.busy}
                            onClick={() => handleApproveBatchItem(batchDetail.id, item.id)}
                          >
                            {isBusy ? "处理中…" : "收录入库"}
                          </button>
                          <button
                            type="button"
                            className="ial-button"
                            data-testid={`pending-batch-reject-${item.id}`}
                            disabled={isBusy || batchAction.busy}
                            onClick={() => handleRejectBatchItem(batchDetail.id, item.id)}
                          >
                            驳回
                          </button>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            )
          ) : null}
        </section>
      )}

      <section className="ial-panel cp-curation-panel">
        <div className="ial-toolbar cp-curation-toolbar">
          <Search value={query} onChange={setQuery} placeholder="搜题目、公司或项目" label="搜索真题、公司、关联项目或 AI 理由" />
          {embedded && isMobile ? importButton : null}
          <label className="cp-curation-select-wrap">
            <select
              className="cp-curation-select"
              aria-label="AI 入库方式筛选"
              value={actionFilter}
              onChange={(event) => setActionFilter(event.target.value)}
            >
              <option value="all">全部入库真题</option>
              <option value="ADAPT">结合经历改写</option>
              <option value="ADMIT">自动收录</option>
            </select>
            <ChevronDown size={14} className="cp-curation-select-chevron" aria-hidden="true" />
          </label>
          <span className="ial-spacer" />
          <small className="cp-tabular cp-curation-count">{admitted.data ? `已入库 ${admittedItems.length} 题` : ""}</small>
        </div>

        <QueryState error={feedbackAction.error} errorDetail={feedbackAction.errorDetail} />
        <QueryState
          {...admitted}
          retry={admitted.reload}
          empty={
            admitted.data && !admittedItems.length && !interviewSets.length
              ? query || actionFilter !== "all"
                ? "没有符合筛选条件的入库面经。"
                : "还没有真题，可导入面经文件、链接或文本。"
              : undefined
          }
        />

        {admittedItems.length > 0 && (
          <ul className="cp-curation-list">
            {admittedItems.map((item) => {
              const reviewed = item.decision_source === "llm" && item.ai_action !== "SKIP";
              const conf = reviewed && formatConfidence(item.confidence);
              return (
                <li
                  key={item.trace_id}
                  className="cp-curation-card"
                  data-testid={`curation-admitted-${item.trace_id}`}
                >
                  <header className="cp-curation-head">
                    <div className="cp-curation-title-wrap">
                      <h3>{item.title}</h3>
                      {item.original_title && item.original_title !== item.title && (
                        <p className="ial-muted">原题 · {item.original_title}</p>
                      )}
                      <div className="cp-curation-meta">
                        {item.company && <span>{item.company}</span>}
                        {item.skill && <span>{item.skill}</span>}
                        {item.difficulty ? (
                          <span className="cp-tabular">难度 {item.difficulty} / 5</span>
                        ) : null}
                        {item.created_at ? (
                          <span className="cp-tabular">{dateText(item.created_at)}</span>
                        ) : null}
                      </div>
                    </div>
                  </header>

                  <div className="cp-curation-rationale" data-testid={`curation-rationale-${item.trace_id}`}>
                    <span
                      className={`cp-curation-badge ${
                        item.ai_action === "ADAPT" ? "is-adapt" : "is-admit"
                      }`}
                    >
                      {reviewed ? (
                        <>
                          <Sparkles size={12} aria-hidden="true" />
                          <span>AI 入库理由</span>
                        </>
                      ) : (
                        "收录记录"
                      )}
                      {` · ${actionLabel(item.ai_action)}`}
                      {conf ? ` · 置信度 ${conf}` : ""}
                    </span>
                    {item.matched_project && (
                      <span className="cp-curation-project-pill">
                        关联项目：{item.matched_project}
                      </span>
                    )}
                    {item.ai_action === "SKIP" ? <p>已从过滤池手动找回。</p> :
                      item.ai_rationale && <p>{item.ai_rationale}</p>}
                  </div>

                  {item.answer_markdown ? (
                    <details className="cp-curation-answer" open>
                      <summary>参考讲解与作答要点</summary>
                      <div className="cp-curation-answer-body">
                        <UnifiedProse text={item.answer_markdown} allowLinks={false} />
                      </div>
                    </details>
                  ) : null}

                  <div className="cp-curation-actions">
                    <ButtonLink to={chatLink("boost", item.title)} primary>
                      <MessageSquare size={14} aria-hidden="true" />
                      <span>带入聊天开练</span>
                    </ButtonLink>
                    <button
                      type="button"
                      className="ial-button cp-rl-dismiss-btn"
                      data-testid={`curation-dismiss-${item.trace_id}`}
                      disabled={feedbackAction.busy}
                      onClick={() => handleDismiss(item)}
                    >
                      <ThumbsDown size={14} aria-hidden="true" />
                      <span>不适合我</span>
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {interviewSets.length > 0 && (
          <div className="cp-interview-sets-block">
            <h3 className="cp-subsection-title">已保存的项目面试题集</h3>
            <ul className="ial-list">
              {interviewSets.map((paper) => (
                <Row
                  icon="notes"
                  key={paper.id}
                  title={paper.title}
                  subtitle={paper.project_name}
                  status="面试题集"
                >
                  <ButtonLink
                    to={chatPromptLink(`/grill 用面经模式逐题拷打「${paper.title}」`, {
                      importId: paper.import_id,
                    })}
                    primary
                  >
                    <Flame size={14} aria-hidden="true" />
                    <span>按这套面经模拟追问</span>
                  </ButtonLink>
                  <button
                    type="button"
                    className="ial-button"
                    aria-expanded={selectedSet === paper}
                    onClick={(event) => {
                      origin.current = event?.currentTarget;
                      setSelectedSet(paper);
                    }}
                  >
                    查看题集
                  </button>
                </Row>
              ))}
            </ul>
            {selectedSet && (
              <section className="ial-open" ref={reveal} aria-label="面试题集">
                <div className="ial-toolbar">
                  <h3>{selectedSet.title}</h3>
                  <span className="ial-spacer" />
                  <button
                    type="button"
                    className="ial-button"
                    onClick={() => {
                      setSelectedSet(undefined);
                      restore();
                    }}
                  >
                    关闭题集
                  </button>
                </div>
                <ol>
                  {selectedSet.questions?.map((question) => (
                    <li key={question.id ?? question.item_id}>{question.title}</li>
                  ))}
                </ol>
                <ButtonLink to={chatLink("digest", selectedSet.title)}>在聊天中消化考点</ButtonLink>
              </section>
            )}
          </div>
        )}
      </section>

      <section className="ial-panel cp-filtered-drawer" aria-label="AI 自动过滤池">
        <button
          type="button"
          className="cp-filtered-drawer-toggle"
          aria-expanded={filteredOpen}
          data-testid="curation-filtered-toggle"
          onClick={() => setFilteredOpen((open) => !open)}
        >
          <span className="cp-filtered-toggle-title">
            <strong>AI 自动过滤池（近 30 天）</strong>
            <small>未收录或手动移除的题目，可按需找回</small>
          </span>
          <span className="cp-filtered-count-pill cp-tabular">
            {filtered.data ? `${filteredItems.length} 题` : "—"} {filteredOpen ? "▴" : "▾"}
          </span>
        </button>

        {filteredOpen && (
          <div className="cp-filtered-drawer-body" data-testid="curation-filtered-list">
            <QueryState
              {...filtered}
              retry={filtered.reload}
              empty={
                filtered.data && !filteredItems.length
                  ? "近 30 天暂无被 AI 自动过滤的题目。"
                  : undefined
              }
            />
            {filteredItems.length > 0 && (
              <ul className="cp-filtered-list">
                {filteredItems.map((item) => (
                  <li
                    key={item.trace_id}
                    className="cp-filtered-row"
                    data-testid={`curation-filtered-${item.trace_id}`}
                  >
                    <div className="cp-filtered-row-main">
                      <strong>{item.title || "未命名题目"}</strong>
                      <p className="cp-filtered-reason">
                        {item.explicit_reward === -1 ? "你标记了「不适合我」。" : item.ai_rationale || "未提供筛选理由。"}
                      </p>
                      <small className="cp-tabular">
                        {[
                          sourceLabels[item.source_kind ?? ""] ?? "",
                          item.decision_source === "llm" && item.explicit_reward !== -1 && formatConfidence(item.confidence)
                            ? `置信度 ${formatConfidence(item.confidence)}`
                            : "",
                          dateText(item.created_at),
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </small>
                    </div>
                    <button
                      type="button"
                      className="ial-button ial-primary"
                      data-testid={`curation-salvage-${item.trace_id}`}
                      disabled={feedbackAction.busy}
                      onClick={() => handleSalvage(item)}
                    >
                      找回并收录
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>
    </>
  );
}
