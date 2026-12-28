import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import {
  curriculumApi,
  type CurriculumImportResponse,
  type CurriculumLessonInput,
} from "../../api/curriculum";
import { useLocale } from "../../i18n";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";

const MAX_HTML_IMPORT_BYTES = 256 * 1024;

interface CurriculumImportModalProps {
  open: boolean;
  onClose: () => void;
  onImported: (result: CurriculumImportResponse) => void;
}

export interface HtmlDraftItem {
  fileName: string;
  byteSize: number;
  external_key: string;
  title: string;
  order_no: string;
  body_html: string;
}

function decodeHtmlEntities(raw: string): string {
  return raw
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");
}

function stripTags(raw: string): string {
  return decodeHtmlEntities(raw.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
}

export function parseExplorableHtmlFile(fileName: string, htmlText: string, english = false): HtmlDraftItem {
  const byteSize = new TextEncoder().encode(htmlText).length;
  if (byteSize === 0) {
    throw new Error(english ? `HTML file "${fileName}" is empty.` : `HTML 文件「${fileName}」内容为空。`);
  }
  if (byteSize > MAX_HTML_IMPORT_BYTES) {
    const kb = (byteSize / 1024).toFixed(1);
    throw new Error(
      english
        ? `HTML file "${fileName}" (${kb} KB) exceeds the 256 KB limit.`
        : `HTML 文件「${fileName}」（${kb} KB）超过单讲 256 KB 体积上限。`,
    );
  }
  const stem = fileName.replace(/\.(?:html|htm)$/i, "").trim() || "explorable_lesson";
  const slug = stem
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 100);
  const titleMatch = htmlText.match(/<title\b[^>]*>([\s\S]*?)<\/title>/i);
  const h1Match = htmlText.match(/<h1\b[^>]*>([\s\S]*?)<\/h1>/i);
  const rawTitle = (titleMatch ? stripTags(titleMatch[1]) : "") || (h1Match ? stripTags(h1Match[1]) : "") || stem;
  const orderMatch = stem.match(/^(\d{1,4})/);
  return {
    fileName,
    byteSize,
    external_key: slug || `html_lesson_${Date.now()}`,
    title: rawTitle.slice(0, 160),
    order_no: orderMatch ? String(Number(orderMatch[1])) : "",
    body_html: htmlText,
  };
}

export function normalizeJsonPayload(raw: unknown, english: boolean): CurriculumLessonInput[] {
  if (Array.isArray(raw)) {
    return raw as CurriculumLessonInput[];
  }
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    if (Array.isArray(obj.items)) {
      return obj.items as CurriculumLessonInput[];
    }
    if (
      typeof obj.external_key === "string" &&
      (typeof obj.body_markdown === "string" || typeof obj.body_html === "string")
    ) {
      return [obj as unknown as CurriculumLessonInput];
    }
  }
  throw new Error(
    english
      ? "Invalid JSON shape: provide a single lesson object (external_key / title / body_markdown or body_html) or a batch { items: [...] }."
      : "JSON 格式不符：请提供单讲对象（含 external_key / title / body_markdown 或 body_html）或 { items: [...] } 批量数组。",
  );
}

export function CurriculumImportModal({
  open,
  onClose,
  onImported,
}: CurriculumImportModalProps) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const [jsonText, setJsonText] = useState("");
  const [htmlDrafts, setHtmlDrafts] = useState<HtmlDraftItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [receipt, setReceipt] = useState<CurriculumImportResponse | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  if (!open) return null;

  async function importItems(items: CurriculumLessonInput[]) {
    if (items.length === 0) {
      setError(text("未检测到可导入的课程精讲条目。", "No curriculum lessons found to import."));
      return false;
    }
    setBusy(true);
    setError(null);
    setReceipt(null);
    try {
      const res = await curriculumApi.importLessons({ items });
      setReceipt(res);
      onImported(res);
      return true;
    } catch (err) {
      setError(normalizeError(err));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setError(null);
    setReceipt(null);
    try {
      const jsonLessons: CurriculumLessonInput[] = [];
      const nextHtmlDrafts: HtmlDraftItem[] = [];
      for (const file of Array.from(fileList)) {
        const lower = file.name.toLowerCase();
        const rawText = await file.text();
        if (lower.endsWith(".html") || lower.endsWith(".htm") || file.type === "text/html") {
          nextHtmlDrafts.push(parseExplorableHtmlFile(file.name, rawText, english));
        } else {
          const parsed = JSON.parse(rawText) as unknown;
          jsonLessons.push(...normalizeJsonPayload(parsed, english));
        }
      }
      if (nextHtmlDrafts.length > 0) {
        setHtmlDrafts(nextHtmlDrafts);
      }
      if (jsonLessons.length > 0 && nextHtmlDrafts.length === 0) {
        await importItems(jsonLessons);
      } else if (jsonLessons.length > 0 && nextHtmlDrafts.length > 0) {
        await importItems(jsonLessons);
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : text("解析文件失败，请检查文件格式与编码。", "Failed to parse file. Check format and encoding."),
      );
    }
  }

  async function handleHtmlDraftsSubmit() {
    if (htmlDrafts.length === 0) return;
    const items: CurriculumLessonInput[] = [];
    for (const draft of htmlDrafts) {
      const ek = draft.external_key.trim();
      const title = draft.title.trim();
      if (!ek || !title) {
        setError(text("请填写每份 HTML 讲义的标识（external_key）与标题。", "Please fill external_key and title for each HTML lesson."));
        return;
      }
      const orderVal = draft.order_no.trim() ? Number(draft.order_no.trim()) : null;
      if (orderVal !== null && (!Number.isInteger(orderVal) || orderVal < 0 || orderVal > 9999)) {
        setError(text("讲次序号需为 0–9999 整数或留空。", "Order number must be an integer 0–9999 or empty."));
        return;
      }
      items.push({
        external_key: ek,
        title,
        order_no: orderVal,
        content_format: "html_explorable",
        body_html: draft.body_html,
      });
    }
    const ok = await importItems(items);
    if (ok) setHtmlDrafts([]);
  }

  async function handlePasteSubmit() {
    if (!jsonText.trim()) return;
    setError(null);
    try {
      const parsed = JSON.parse(jsonText) as unknown;
      const items = normalizeJsonPayload(parsed, english);
      await importItems(items);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : text("JSON 语法错误，请检查后重试。", "Invalid JSON syntax. Please check and retry."),
      );
    }
  }

  const updateHtmlDraft = (idx: number, patch: Partial<HtmlDraftItem>) => {
    setHtmlDrafts((prev) => prev.map((it, i) => (i === idx ? { ...it, ...patch } : it)));
  };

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
            <h2 id="cp-cur-import-title">
              {text("导入精讲课程（JSON / 可交互 HTML）", "Import Curriculum (JSON / Explorable HTML)")}
            </h2>
            <p>
              {text(
                "支持离线单文件可交互 HTML 讲义（沙盒隔离、零外链、自动抽离纯语义上下文）或结构化 JSON，按 external_key 幂等更新，绝不覆盖个人笔记与 SRS 进度。",
                "Supports offline single-file explorable HTML lessons (strict sandbox, zero external links, semantic extraction) or JSON packs. Idempotent by external_key without overwriting personal notes or SRS progress.",
              )}
            </p>
          </div>
          <button
            type="button"
            className="ial-button"
            data-testid="curriculum-import-close-btn"
            onClick={onClose}
            disabled={busy}
          >
            {text("关闭", "Close")}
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
          <p>
            {text(
              "拖入 .html 可交互讲义（≤ 256 KB，零外链）或 .json 精讲包",
              "Drop .html explorable lessons (≤ 256 KB, offline) or .json packs here",
            )}
          </p>
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,.html,.htm,application/json,text/html"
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
            {text("选择 HTML / JSON 文件", "Choose HTML / JSON Files")}
          </button>
        </div>

        {htmlDrafts.length > 0 ? (
          <div className="cp-cur-html-drafts" data-testid="curriculum-import-html-preview">
            <div className="cp-cur-html-drafts-head">
              <strong>
                {text(
                  `待导入的可交互 HTML 讲义（${htmlDrafts.length} 份）`,
                  `Explorable HTML lessons ready (${htmlDrafts.length})`,
                )}
              </strong>
              <button
                type="button"
                className="ial-button"
                disabled={busy}
                onClick={() => setHtmlDrafts([])}
              >
                {text("清空", "Clear")}
              </button>
            </div>
            {htmlDrafts.map((draft, idx) => (
              <div key={`${draft.fileName}-${idx}`} className="cp-cur-html-draft-row">
                <div className="cp-cur-html-draft-meta">
                  <span className="cp-cur-html-filename">{draft.fileName}</span>
                  <span className="cp-cur-html-size cp-tabular">
                    {(draft.byteSize / 1024).toFixed(1)} KB
                  </span>
                </div>
                <div className="cp-cur-html-fields">
                  <label className="cp-cur-field">
                    <span>{text("讲义标题", "Title")}</span>
                    <input
                      type="text"
                      value={draft.title}
                      maxLength={160}
                      data-testid={`curriculum-html-title-${idx}`}
                      onChange={(ev) => updateHtmlDraft(idx, { title: ev.target.value })}
                    />
                  </label>
                  <label className="cp-cur-field">
                    <span>{text("唯一标识 (external_key)", "Key (external_key)")}</span>
                    <input
                      type="text"
                      value={draft.external_key}
                      maxLength={120}
                      data-testid={`curriculum-html-key-${idx}`}
                      onChange={(ev) => updateHtmlDraft(idx, { external_key: ev.target.value })}
                    />
                  </label>
                  <label className="cp-cur-field is-narrow">
                    <span>{text("讲次序号", "Order")}</span>
                    <input
                      type="number"
                      min={0}
                      max={9999}
                      placeholder="—"
                      value={draft.order_no}
                      data-testid={`curriculum-html-order-${idx}`}
                      onChange={(ev) => updateHtmlDraft(idx, { order_no: ev.target.value })}
                    />
                  </label>
                </div>
              </div>
            ))}
            <div className="cp-cur-html-actions">
              <button
                type="button"
                className="ial-button ial-primary"
                data-testid="curriculum-import-html-submit-btn"
                disabled={busy}
                onClick={() => void handleHtmlDraftsSubmit()}
              >
                {busy
                  ? text("安全校验与导入中…", "Validating & Importing…")
                  : text(`导入 ${htmlDrafts.length} 份 HTML 讲义`, `Import ${htmlDrafts.length} HTML Lesson(s)`)}
              </button>
            </div>
          </div>
        ) : (
          <label className="cp-cur-paste-label">
            <span>
              {text("或直接粘贴精讲 JSON（支持单讲或 ", "Or paste lesson JSON directly (single lesson or ")}
              {"{ items: [...] }"}
              {text("）", ")")}
            </span>
            <textarea
              className="cp-cur-paste-area"
              data-testid="curriculum-import-textarea"
              rows={6}
              value={jsonText}
              onChange={(ev) => setJsonText(ev.target.value)}
              placeholder={'{\n  "external_key": "d4_hybrid_rag_v2",\n  "order_no": 1,\n  "title": "第 1 讲 · Hybrid RAG v2 检索与重排",\n  "body_markdown": "## 1. 核心架构 {#sec_arch}\\n..."\n}'}
            />
          </label>
        )}

        <ErrorNotice error={error} inlineDetails />

        {receipt ? (
          <div className="cp-cur-receipt" role="status" data-testid="curriculum-import-receipt">
            <div>
              <strong>
                {text(
                  `导入完成：新增 ${receipt.imported} 讲 · 更新 ${receipt.updated} 讲 · 无变化 ${receipt.unchanged} 讲`,
                  `Import complete: ${receipt.imported} added · ${receipt.updated} updated · ${receipt.unchanged} unchanged`,
                )}
              </strong>
              <p>
                {text(
                  `共写入/同步 ${totalCards} 张 SRS 抽查卡片，已抽离纯语义正文加入知识检索索引。`,
                  `Synced ${totalCards} SRS drill card(s) and indexed semantic text for companion AI.`,
                )}
              </p>
            </div>
            {firstImported ? (
              <Link
                to={`/chat?study_note=${firstImported.note_id}&tab=read`}
                className="cp-cur-receipt-cta"
                data-testid="curriculum-import-open-study-link"
                onClick={onClose}
              >
                {text("进入分屏精读 →", "Open Split Study →")}
              </Link>
            ) : null}
          </div>
        ) : null}

        <footer className="cp-cur-modal-foot">
          <code className="cp-cur-cli-hint">
            {text("CLI 批量导入：", "CLI batch import: ")}interviewbuddy curriculum import ./lessons/
          </code>
          {htmlDrafts.length === 0 ? (
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="curriculum-import-submit-btn"
              disabled={busy || !jsonText.trim()}
              onClick={() => void handlePasteSubmit()}
            >
              {busy ? text("导入中…", "Importing…") : text("导入粘贴的 JSON", "Import Pasted JSON")}
            </button>
          ) : null}
        </footer>
      </div>
    </div>
  );
}
