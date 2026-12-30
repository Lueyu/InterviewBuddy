import type { FormEvent, RefObject } from "react";
import { PASTE_SOURCE_PLATFORMS } from "./projectCollectionHelpers";

export interface ProjectIngestPanelProps {
  repoScanEnabled: boolean;
  pptxRedactionEnabled: boolean;
  ingestTab: "url" | "paste";
  setIngestTab: (next: "url" | "paste") => void;
  scanUrl: string;
  setScanUrl: (next: string) => void;
  pasteText: string;
  setPasteText: (next: string) => void;
  pastePlatform: string;
  setPastePlatform: (next: string) => void;
  pasteSplitMulti: boolean;
  setPasteSplitMulti: (next: boolean) => void;
  dragging: boolean;
  setDragging: (next: boolean) => void;
  busy: boolean;
  fileInputRef: RefObject<HTMLInputElement>;
  onUrlScan: (event: FormEvent) => void;
  onPasteImport: () => void;
  onEphemeralUpload: (fileList: FileList | null) => void;
}

export function ProjectIngestPanel({
  repoScanEnabled,
  pptxRedactionEnabled,
  ingestTab,
  setIngestTab,
  scanUrl,
  setScanUrl,
  pasteText,
  setPasteText,
  pastePlatform,
  setPastePlatform,
  pasteSplitMulti,
  setPasteSplitMulti,
  dragging,
  setDragging,
  busy,
  fileInputRef,
  onUrlScan,
  onPasteImport,
  onEphemeralUpload,
}: ProjectIngestPanelProps) {
  return (
      <section className="ial-panel cp-proj-ingest-panel" aria-label="导入经历和项目">
        <div className="cp-proj-ingest-grid">
          {repoScanEnabled && ingestTab === "url" ? (
            <form className="cp-proj-url-box" onSubmit={onUrlScan}>
              <div className="cp-proj-box-head">
                <h3>在线链接</h3>
                <button
                  type="button"
                  className="ial-button"
                  data-testid="project-switch-paste-tab"
                  onClick={() => setIngestTab("paste")}
                >
                  改用粘贴经历
                </button>
              </div>
              <p className="cp-proj-box-desc">
                GitHub、Gitee 等仓库由配对的在线设备读取。简历或作品集若需登录，请粘贴经历或上传 PDF。
              </p>
              <div className="cp-proj-url-row">
                <input
                  type="url"
                  aria-label="项目或在线简历链接"
                  data-testid="project-url-input"
                  placeholder="粘贴仓库、作品集或简历链接"
                  value={scanUrl}
                  disabled={busy}
                  onChange={(event) => setScanUrl(event.target.value)}
                />
                <button
                  type="submit"
                  className="ial-button ial-primary"
                  data-testid="project-url-submit"
                  disabled={busy || !scanUrl.trim()}
                >
                  {busy ? "扫描中…" : "扫描链接"}
                </button>
              </div>
            </form>
          ) : (
            <div className="cp-proj-url-box" data-testid="project-paste-box">
              <div className="cp-proj-box-head">
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <h3>{repoScanEnabled ? "粘贴项目经历" : "粘贴咨询经历"}</h3>
                  {repoScanEnabled && (
                    <button
                      type="button"
                      className="ial-button"
                      data-testid="project-switch-url-tab"
                      onClick={() => setIngestTab("url")}
                      >
                      返回链接扫描
                    </button>
                  )}
                </div>
                <select
                  aria-label="经历来源平台"
                  data-testid="project-paste-platform"
                  value={pastePlatform}
                  disabled={busy}
                  onChange={(event) => setPastePlatform(event.target.value)}
                >
                  {PASTE_SOURCE_PLATFORMS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
              <p className="cp-proj-box-desc">
                {repoScanEnabled
                  ? "从招聘网站或简历复制项目经历，提取技术栈和量化成果。"
                  : "请先隐去客户实名，再提取问题、假设和量化成果。"}
              </p>
              <textarea
                rows={4}
                aria-label="项目或简历经历文本"
                data-testid="project-paste-textarea"
                placeholder={
                  repoScanEnabled
                    ? "粘贴 1 至 6 段项目经历，至少 20 字"
                    : "粘贴 1 至 6 段咨询或战略分析经历，至少 20 字"
                }
                value={pasteText}
                disabled={busy}
                onChange={(event) => setPasteText(event.target.value)}
                className="cp-proj-paste-text"
              />
              <div className="cp-proj-paste-actions">
                <label>
                  <input
                    type="checkbox"
                    checked={pasteSplitMulti}
                    disabled={busy}
                    onChange={(event) => setPasteSplitMulti(event.target.checked)}
                  />
                  <span>{repoScanEnabled ? "自动拆分项目" : "自动拆分案例"}</span>
                </label>
                <button
                  type="button"
                  className="ial-button ial-primary"
                  data-testid="project-paste-submit"
                  disabled={busy || pasteText.trim().length < 20}
                  onClick={onPasteImport}
                >
                  {busy
                    ? "解析中…"
                    : repoScanEnabled
                      ? "解析并导入项目"
                      : "解析并导入案例"}
                </button>
              </div>
            </div>
          )}

          <div
            className={`cp-proj-dropzone${dragging ? " is-dragging" : ""}`}
            data-testid="project-ephemeral-dropzone"
            role="button"
            tabIndex={busy ? -1 : 0}
            aria-disabled={busy}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                if (!busy) fileInputRef.current?.click();
              }
            }}
            onClick={() => { if (!busy) fileInputRef.current?.click(); }}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              onEphemeralUpload(event.dataTransfer.files);
            }}
          >
            <input
              ref={fileInputRef}
              type="file"
              hidden
              data-testid="project-ephemeral-file"
              aria-label={repoScanEnabled ? "选择本地简历或项目压缩包" : "选择本地简历或商业案例文档"}
              accept={
                repoScanEnabled
                  ? ".pptx,.pdf,.docx,.html,.htm,.md,.markdown,.txt,.json,.zip"
                  : ".pptx,.pdf,.docx,.html,.htm,.md,.markdown,.txt"
              }
              onChange={(event) => onEphemeralUpload(event.target.files)}
            />
            <div className="cp-proj-drop-title">
              {busy
                ? "导入中…"
                : pptxRedactionEnabled
                  ? "点击或拖入案例 PPTX、PDF 或简历"
                  : "选择或拖入简历、项目材料"}
            </div>
            <p className="cp-proj-drop-formats">
              {pptxRedactionEnabled
                ? "支持 PPTX（含演讲者备注）· PDF · DOCX · Markdown · TXT · 选择后直接解析"
                : "支持 PPTX、PDF、DOCX、HTML、JSON、Markdown、TXT。项目 ZIP 仅限本机自托管。"}
            </p>
            <div className="cp-privacy-badge" data-testid="ephemeral-privacy-badge">
              保存提取的项目档案与记忆，不长期保存原文件。
            </div>
          </div>
        </div>
      </section>
  );
}
