import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import {
  curriculumApi,
  type CurriculumImportResponse,
  type CurriculumLessonInput,
} from "../../api/curriculum";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";

interface CurriculumImportModalProps {
  open: boolean;
  onClose: () => void;
  onImported: (result: CurriculumImportResponse) => void;
}

function normalizeJsonPayload(raw: unknown): CurriculumLessonInput[] {
  if (Array.isArray(raw)) {
    return raw as CurriculumLessonInput[];
  }
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    if (Array.isArray(obj.items)) {
      return obj.items as CurriculumLessonInput[];
    }
    if (typeof obj.external_key === "string" && typeof obj.body_markdown === "string") {
      return [obj as unknown as CurriculumLessonInput];
    }
  }
  throw new Error(
    "JSON 格式不符：请提供单讲对象（含 external_key / title / body_markdown）或 { items: [...] } 批量数组。",
  );
}

export function CurriculumImportModal({
  open,
  onClose,
  onImported,
}: CurriculumImportModalProps) {
  const [jsonText, setJsonText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [receipt, setReceipt] = useState<CurriculumImportResponse | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  if (!open) return null;

  async function importItems(items: CurriculumLessonInput[]) {
    if (items.length === 0) {
      setError("未检测到可导入的课程精讲条目。");
      return;
    }
    setBusy(true);
    setError(null);
    setReceipt(null);
    try {
      const res = await curriculumApi.importLessons({ items });
      setReceipt(res);
      onImported(res);
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setError(null);
    try {
      const merged: CurriculumLessonInput[] = [];
      for (const file of Array.from(fileList)) {
        const text = await file.text();
        const parsed = JSON.parse(text) as unknown;
        merged.push(...normalizeJsonPayload(parsed));
      }
      await importItems(merged);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "解析 JSON 文件失败，请检查文件编码与语法。",
      );
    }
  }

  async function handlePasteSubmit() {
    if (!jsonText.trim()) return;
    setError(null);
    try {
      const parsed = JSON.parse(jsonText) as unknown;
      const items = normalizeJsonPayload(parsed);
      await importItems(items);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "JSON 语法错误，请检查后重试。",
      );
    }
  }

  const firstImported = receipt?.items[0];
  const totalCards = (receipt?.items ?? []).reduce(
    (sum, it) => sum + (it.cards_created || 0) + (it.cards_updated || 0),
    0,
  );

  return (
    <div
      className="cp-cur-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cp-cur-import-title"
      data-testid="curriculum-import-modal"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget && !busy) onClose();
      }}
    >
      <div className="cp-cur-modal-card">
        <header className="cp-cur-modal-head">
          <div>
            <h2 id="cp-cur-import-title">导入精讲课程 JSON</h2>
            <p>
              按 external_key 幂等更新，重复导入只升级精讲正文与卡片题面，绝不覆盖你的个人笔记与 SRS 进度。
            </p>
          </div>
          <button
            type="button"
            className="ial-button"
            data-testid="curriculum-import-close-btn"
            onClick={onClose}
            disabled={busy}
          >
            关闭
          </button>
        </header>

        <div
          className={`cp-cur-dropzone${dragOver ? " is-over" : ""}`}
          data-testid="curriculum-import-dropzone"
          onDragOver={(ev) => {
            ev.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(ev) => {
            ev.preventDefault();
            setDragOver(false);
            void handleFiles(ev.dataTransfer.files);
          }}
        >
          <Icon name="file" size={20} />
          <p>拖入一个或多个 .json 精讲文件，或点击选择文件（自动按目录幂等写入）</p>
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            multiple
            hidden
            data-testid="curriculum-import-file-input"
            onChange={(ev) => {
              void handleFiles(ev.target.files);
              ev.target.value = "";
            }}
          />
          <button
            type="button"
            className="ial-button"
            disabled={busy}
            onClick={() => fileInputRef.current?.click()}
          >
            选择 JSON 文件
          </button>
        </div>

        <label className="cp-cur-paste-label">
          <span>或直接粘贴精讲 JSON（支持单讲或 {"{ items: [...] }"}）</span>
          <textarea
            className="cp-cur-paste-area"
            data-testid="curriculum-import-textarea"
            rows={7}
            value={jsonText}
            onChange={(ev) => setJsonText(ev.target.value)}
            placeholder={'{\n  "external_key": "d4_hybrid_rag_v2",\n  "order_no": 1,\n  "title": "第 1 讲 · Hybrid RAG v2 检索与重排",\n  "body_markdown": "## 1. 核心架构 {#sec_arch}\\n..."\n}'}
          />
        </label>

        <ErrorNotice error={error} />

        {receipt ? (
          <div className="cp-cur-receipt" role="status" data-testid="curriculum-import-receipt">
            <div>
              <strong>
                导入完成：新增 {receipt.imported} 讲 · 更新 {receipt.updated} 讲 · 无变化{" "}
                {receipt.unchanged} 讲
              </strong>
              <p>共写入/同步 {totalCards} 张 SRS 抽查卡片，已加入知识检索索引。</p>
            </div>
            {firstImported ? (
              <Link
                to={`/chat?study_note=${firstImported.note_id}&tab=read`}
                className="cp-cur-receipt-cta"
                data-testid="curriculum-import-open-study-link"
                onClick={onClose}
              >
                进入分屏精读 →
              </Link>
            ) : null}
          </div>
        ) : null}

        <footer className="cp-cur-modal-foot">
          <code className="cp-cur-cli-hint">CLI 批量导入：interviewbuddy curriculum import ./lessons/</code>
          <button
            type="button"
            className="ial-button ial-primary"
            data-testid="curriculum-import-submit-btn"
            disabled={busy || !jsonText.trim()}
            onClick={() => void handlePasteSubmit()}
          >
            {busy ? "导入中…" : "导入粘贴的 JSON"}
          </button>
        </footer>
      </div>
    </div>
  );
}
