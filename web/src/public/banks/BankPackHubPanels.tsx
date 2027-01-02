import React from 'react';
import type { ChunkedImportProgress } from './banksHubApi';
import type { BankRegistryPack } from './registrySnapshot';

export function BankPackImportSheet({
  pack,
  topics,
  phase,
  progress,
  error,
  english,
  onToggleTopic,
  onConfirmImport,
  onClose,
  onGoWorkspace,
}: {
  pack: BankRegistryPack;
  topics: string[];
  phase: 'ready' | 'downloading' | 'importing' | 'done' | 'error';
  progress: ChunkedImportProgress | null;
  error: string | null;
  english: boolean;
  onToggleTopic: (key: string) => void;
  onConfirmImport: () => void;
  onClose: () => void;
  onGoWorkspace: () => void;
}) {
  const text = (zh: string, en: string) => (english ? en : zh);
  const selectedCount = pack.taxonomy.reduce((acc, t) => acc + (topics.includes(t.key) ? t.count : 0), 0);

  return (
    <div
      className="ib-banks-sheet-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={text('导入题库包到工作台', 'Import question pack to workspace')}
      onClick={(e) => {
        if (e.target === e.currentTarget && phase !== 'importing') onClose();
      }}
    >
      <div className="ib-banks-sheet" data-testid="ib-hub-import-sheet">
        <div className="ib-banks-sheet-head">
          <h2>{text('导入到个人工作台', 'Import to Your Workspace')}</h2>
          <button
            type="button"
            className="ib-banks-btn ib-banks-btn-ghost"
            disabled={phase === 'importing'}
            onClick={onClose}
          >
            {text('关闭', 'Close')}
          </button>
        </div>
        <div className="ib-banks-mono-meta">
          {english ? pack.title_en : pack.title_zh} · ib-bank/v1 · SHA-256:{' '}
          {pack.content_sha256.slice(0, 12)}
        </div>

        {phase === 'ready' ? (
          <>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
              {text(
                '按能力模块筛选本次导入范围（默认全选，已有同题自动按指纹幂等跳过）：',
                'Select modules to import (duplicates are automatically skipped):',
              )}
            </div>
            <div className="ib-banks-subset-chips">
              {pack.taxonomy.map((t) => {
                const active = topics.includes(t.key);
                return (
                  <button
                    key={t.key}
                    type="button"
                    className={`ib-banks-subset-btn ${active ? 'is-selected' : ''}`}
                    onClick={() => onToggleTopic(t.key)}
                  >
                    {active ? '✓ ' : ''}
                    {t.key} ({t.count})
                  </button>
                );
              })}
            </div>
            <button
              type="button"
              className="ib-banks-btn ib-banks-btn-primary ib-banks-btn-lg"
              data-testid="ib-hub-confirm-import-btn"
              onClick={onConfirmImport}
            >
              {text(`确认无损导入 ${selectedCount} 题`, `Confirm Import (${selectedCount} Questions)`)}
            </button>
            <a
              className="ib-banks-btn ib-banks-btn-secondary"
              href={pack.download_json_url}
              download={`${pack.slug}.ib-bank.json`}
            >
              {text('仅下载离线 .ib-bank.json 文件', 'Download Offline .ib-bank.json Instead')}
            </a>
          </>
        ) : null}

        {phase === 'downloading' ? (
          <div className="ib-banks-progress-box">
            <strong>{text('正在从静态镜像拉取题库包…', 'Fetching bundle from static mirror…')}</strong>
            <span>{text('下载全程直连静态加速，不消耗任何 LLM 额度。', 'Zero LLM tokens used.')}</span>
          </div>
        ) : null}

        {phase === 'importing' && progress ? (
          <div className="ib-banks-progress-box">
            <strong>
              {text(
                `分批无损写入中：${progress.processed} / ${progress.total} 题`,
                `Importing: ${progress.processed} / ${progress.total}`,
              )}
            </strong>
            <div className="ib-banks-progress-bar">
              <div
                className="ib-banks-progress-fill"
                style={{ width: `${Math.round((progress.processed / Math.max(1, progress.total)) * 100)}%` }}
              />
            </div>
            <span className="ib-banks-mono-meta">
              {text(
                `新增 ${progress.inserted} · 幂等跳过 ${progress.skipped}`,
                `Inserted ${progress.inserted} · Skipped ${progress.skipped}`,
              )}
            </span>
          </div>
        ) : null}

        {phase === 'done' && progress ? (
          <div className="ib-banks-progress-box" data-testid="ib-hub-import-success">
            <strong>{text('导入完成', 'Import Complete')}</strong>
            <span>
              {text(
                `本次新增 ${progress.inserted} 题，自动幂等跳过已存在 ${progress.skipped} 题。`,
                `Inserted ${progress.inserted} new questions, skipped ${progress.skipped} existing duplicates.`,
              )}
            </span>
            <div style={{ display: 'flex', gap: 10, marginTop: 8, flexWrap: 'wrap' }}>
              <button type="button" className="ib-banks-btn ib-banks-btn-primary" onClick={onGoWorkspace}>
                {text('前往工作台题库开始刷题 →', 'Open Workspace Question Bank →')}
              </button>
              <button type="button" className="ib-banks-btn ib-banks-btn-secondary" onClick={onClose}>
                {text('留在广场继续挑选', 'Continue Browsing')}
              </button>
            </div>
          </div>
        ) : null}

        {phase === 'error' ? (
          <div className="ib-banks-degraded-banner" role="alert">
            <span>{error}</span>
            <button type="button" className="ib-banks-btn ib-banks-btn-secondary" onClick={onConfirmImport}>
              {text('重试导入', 'Retry')}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

export function InlinePackPreviewPanel({
  pack,
  selectedTopics,
  onToggleTopic,
  onImport,
  english,
}: {
  pack: BankRegistryPack;
  selectedTopics: string[];
  onToggleTopic: (key: string) => void;
  onImport: () => void;
  english: boolean;
}) {
  const text = (zh: string, en: string) => (english ? en : zh);
  const selectedCount = pack.taxonomy.reduce((acc, t) => acc + (selectedTopics.includes(t.key) ? t.count : 0), 0);

  return (
    <section className="ib-banks-inline-preview" data-testid={`ib-pack-preview-${pack.slug}`}>
      <div className="ib-banks-preview-head">
        <h3>
          {text('展开预览：', 'Preview: ')}
          {english ? pack.title_en : pack.title_zh}
        </h3>
        <span className="ib-banks-sha-pill">
          SHA-256: {pack.content_sha256.slice(0, 12)} · {text('已校验零隐私泄漏', 'Privacy-Verified')}
        </span>
      </div>

      <div className="ib-banks-subset-chips" role="group" aria-label={text('按模块勾选导入子集', 'Select modules')}>
        {pack.taxonomy.map((t) => {
          const sel = selectedTopics.includes(t.key);
          return (
            <button
              key={t.key}
              type="button"
              className={`ib-banks-subset-btn ${sel ? 'is-selected' : ''}`}
              onClick={() => onToggleTopic(t.key)}
            >
              {sel ? '✓ ' : ''}
              {t.key} ({t.count})
            </button>
          );
        })}
      </div>

      <div className="ib-banks-samples">
        {pack.sample_questions.map((s) => (
          <div key={s.short_code} className="ib-banks-sample-row">
            <span className="ib-banks-sample-code">{s.short_code}</span>
            <span>
              <strong>{s.title}</strong>
              {s.has_exhibit && s.exhibit_title ? ` · [${s.exhibit_title}]` : ''}
            </span>
          </div>
        ))}
      </div>

      <div className="ib-banks-preview-foot">
        <span className="ib-banks-mono-meta">
          {text(
            `已选 ${selectedTopics.length} / ${pack.taxonomy.length} 个模块，共 ${selectedCount} 题`,
            `Selected ${selectedTopics.length}/${pack.taxonomy.length} modules (${selectedCount} questions)`,
          )}
        </span>
        <button type="button" className="ib-banks-btn ib-banks-btn-primary" onClick={onImport}>
          {text(`导入已选 ${selectedCount} 题到工作台`, `Import Selected ${selectedCount} Questions`)}
        </button>
      </div>
    </section>
  );
}
