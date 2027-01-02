import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import ByoAiPromptCard from '../../public/banks/ByoAiPromptCard';
import {
  commitPackImportRaw,
  downloadWorkspaceBankExport,
  fetchBankRegistry,
  fetchRemotePackBundle,
  importPackBundleChunked,
  previewPackImportRaw,
  type ChunkedImportProgress,
  type IbBankBundleJson,
  type PackImportDryRunResult,
} from '../../public/banks/banksHubApi';
import { BANK_REGISTRY_FALLBACK, type BankRegistryPack } from '../../public/banks/registrySnapshot';
import { useDialogFocusTrap } from '../kit/useDialogFocusTrap';
import '../../public/banks/banks.css';
import './bankPackDrawer.css';

export interface BankPackDrawerProps {
  initialTab: 'import' | 'export';
  selectedShortCodes?: string[];
  onClose: () => void;
  onImported: () => void;
}

export default function BankPackDrawer({
  initialTab,
  selectedShortCodes = [],
  onClose,
  onImported,
}: BankPackDrawerProps) {
  const [tab, setTab] = useState<'import' | 'export'>(initialTab);
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocusTrap({ open: true, containerRef: dialogRef, onClose });

  // Import state
  const [hubPacks, setHubPacks] = useState<BankRegistryPack[]>(BANK_REGISTRY_FALLBACK.packs);
  const [rawJson, setRawJson] = useState('');
  const [loadedBundle, setLoadedBundle] = useState<IbBankBundleJson | null>(null);
  const [loadedSourceName, setLoadedSourceName] = useState<string>('');
  const [dryRun, setDryRun] = useState<PackImportDryRunResult | null>(null);
  const [selectedTopics, setSelectedTopics] = useState<string[]>([]);
  const [busyMsg, setBusyMsg] = useState<string | null>(null);
  const [progress, setProgress] = useState<ChunkedImportProgress | null>(null);
  const [doneSummary, setDoneSummary] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [showByoGuide, setShowByoGuide] = useState(false);

  // Export state
  const [exportScope, setExportScope] = useState<'mine' | 'all' | 'selected'>(
    selectedShortCodes.length > 0 ? 'selected' : 'mine',
  );
  const [exportTitle, setExportTitle] = useState('');
  const [exportBusy, setExportBusy] = useState(false);

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);

  useEffect(() => {
    const ac = new AbortController();
    fetchBankRegistry(ac.signal).then((res) => {
      if (!ac.signal.aborted) setHubPacks(res.registry.packs);
    });
    return () => ac.abort();
  }, []);

  async function runDryRunOnText(text: string, sourceLabel: string) {
    setErrorMsg(null);
    setDoneSummary(null);
    setLoadedBundle(null);
    setBusyMsg('正在校验 ib-bank/v1 协议并计算幂等去重…');
    try {
      const res = await previewPackImportRaw(text);
      setDryRun(res);
      setLoadedSourceName(sourceLabel);
      setSelectedTopics(res.taxonomy.map((t) => t.key));
    } catch (err) {
      setDryRun(null);
      setErrorMsg(err instanceof Error ? err.message : 'JSON 校验失败，请检查是否符合 ib-bank/v1 格式。');
    } finally {
      setBusyMsg(null);
    }
  }

  async function handlePickHubPack(pack: BankRegistryPack) {
    setErrorMsg(null);
    setDoneSummary(null);
    setDryRun(null);
    setRawJson('');
    setBusyMsg(`正在拉取「${pack.title_zh}」…`);
    try {
      const bundle = await fetchRemotePackBundle(pack);
      setLoadedBundle(bundle);
      setLoadedSourceName(`${pack.slug}.ib-bank.json`);
      // Run dry-run on first 200 or full small bundle cleanly
      if (bundle.questions.length <= 200) {
        const res = await previewPackImportRaw(JSON.stringify(bundle));
        setDryRun(res);
        setSelectedTopics(res.taxonomy.map((t) => t.key));
      } else {
        setDryRun({
          dry_run: true,
          pack: {
            slug: pack.slug,
            title_zh: pack.title_zh,
            question_count: bundle.questions.length,
          },
          total_in_bundle: bundle.questions.length,
          selected_count: bundle.questions.length,
          will_insert: bundle.questions.length,
          will_skip: 0,
          will_update: 0,
          taxonomy: pack.taxonomy,
          sample_new_titles: bundle.questions.slice(0, 4).map((q) => String(q.title || '')),
        });
        setSelectedTopics(pack.taxonomy.map((t) => t.key));
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '拉取公开题库包失败，请重试或改用本地文件导入。');
    } finally {
      setBusyMsg(null);
    }
  }

  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setErrorMsg(null);
    setDoneSummary(null);
    try {
      const txt = await file.text();
      if (txt.length > 2_000_000) {
        // Large file (e.g. full 979 pack): parse in browser and use chunked import!
        const parsed = JSON.parse(txt) as IbBankBundleJson;
        if (parsed.schema_version !== 'ib-bank/v1' || !Array.isArray(parsed.questions)) {
          throw new Error('文件不符合 ib-bank/v1 协议。');
        }
        setLoadedBundle(parsed);
        setLoadedSourceName(file.name);
        const counts = new Map<string, number>();
        for (const q of parsed.questions) {
          const k = String(q.topic || '通用');
          counts.set(k, (counts.get(k) || 0) + 1);
        }
        const taxonomy = [...counts.entries()].map(([key, count]) => ({ key, count }));
        setDryRun({
          dry_run: true,
          pack: {
            slug: String(parsed.pack?.slug || 'uploaded-pack'),
            title_zh: String(parsed.pack?.title_zh || file.name),
            question_count: parsed.questions.length,
          },
          total_in_bundle: parsed.questions.length,
          selected_count: parsed.questions.length,
          will_insert: parsed.questions.length,
          will_skip: 0,
          will_update: 0,
          taxonomy,
          sample_new_titles: parsed.questions.slice(0, 4).map((q) => String(q.title || '')),
        });
        setSelectedTopics(taxonomy.map((t) => t.key));
      } else {
        setRawJson(txt);
        await runDryRunOnText(txt, file.name);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '读取文件失败，请确认是合法 UTF-8 JSON。');
    }
  }

  async function handleCommitImport() {
    setErrorMsg(null);
    setDoneSummary(null);
    setProgress(null);
    try {
      if (loadedBundle) {
        setBusyMsg('正在分批无损写入工作空间…');
        const allTopics = (dryRun?.taxonomy || []).map((t) => t.key);
        const isSubset = selectedTopics.length > 0 && selectedTopics.length < allTopics.length;
        const res = await importPackBundleChunked(loadedBundle, {
          selectedTopics: isSubset ? selectedTopics : undefined,
          onProgress: (p) => setProgress(p),
        });
        setDoneSummary(`导入完成：新增 ${res.inserted} 题，自动幂等跳过已存在 ${res.skipped} 题（0 LLM 消耗）。`);
      } else if (rawJson.trim()) {
        setBusyMsg('正在无损入库…');
        const allTopics = (dryRun?.taxonomy || []).map((t) => t.key);
        const isSubset = selectedTopics.length > 0 && selectedTopics.length < allTopics.length;
        const res = await commitPackImportRaw(rawJson, isSubset ? selectedTopics : undefined);
        setDoneSummary(`导入完成：新增 ${res.inserted} 题，自动幂等跳过已存在 ${res.skipped} 题（0 LLM 消耗）。`);
      } else {
        setErrorMsg('请先选择公开包、上传 .ib-bank.json 或粘贴 AI 生成的 JSON。');
        return;
      }
      onImported();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '导入失败，请稍后重试。');
    } finally {
      setBusyMsg(null);
    }
  }

  async function handleExport(format: 'ib_bank_json' | 'markdown_zip') {
    setErrorMsg(null);
    setExportBusy(true);
    try {
      await downloadWorkspaceBankExport({
        format,
        scope: exportScope,
        shortCodes: exportScope === 'selected' ? selectedShortCodes : undefined,
        title: exportTitle.trim() || undefined,
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '导出失败，请检查当前范围内是否有可导出题目。');
    } finally {
      setExportBusy(false);
    }
  }

  const selectedCountEstimate = (dryRun?.taxonomy || []).reduce(
    (acc, t) => acc + (selectedTopics.includes(t.key) ? t.count : 0),
    0,
  );

  return (
    <div
      className="cp-pack-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busyMsg && !exportBusy) onClose();
      }}
    >
      <div
        ref={dialogRef}
        className="cp-pack-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="结构化题库包导入与脱敏导出"
        data-testid="bank-pack-drawer"
        tabIndex={-1}
      >
        <header className="cp-pack-drawer-head">
          <h2>结构化题库包（ib-bank/v1）</h2>
          <button
            type="button"
            className="ib-banks-btn ib-banks-btn-ghost"
            disabled={Boolean(busyMsg) || exportBusy}
            onClick={onClose}
          >
            关闭
          </button>
        </header>

        <div className="cp-pack-drawer-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'import'}
            className={`cp-pack-tab-btn ${tab === 'import' ? 'is-active' : ''}`}
            data-testid="pack-drawer-tab-import"
            onClick={() => {
              setTab('import');
              setErrorMsg(null);
            }}
          >
            导入结构化题库包
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'export'}
            className={`cp-pack-tab-btn ${tab === 'export' ? 'is-active' : ''}`}
            data-testid="pack-drawer-tab-export"
            onClick={() => {
              setTab('export');
              setErrorMsg(null);
            }}
          >
            脱敏导出共享包
          </button>
        </div>

        <div className="cp-pack-drawer-body">
          {errorMsg ? (
            <div className="cp-pack-error" role="alert">
              {errorMsg}
            </div>
          ) : null}

          {tab === 'import' ? (
            <>
              <div>
                <div className="cp-pack-section-label">
                  方式 1 · 直选官方多行业广场包（零 LLM，已有同题自动跳过）
                </div>
                <div className="cp-pack-hub-list">
                  {hubPacks.map((p) => (
                    <button
                      key={p.slug}
                      type="button"
                      className={`cp-pack-hub-item ${loadedSourceName === `${p.slug}.ib-bank.json` ? 'is-active' : ''}`}
                      disabled={Boolean(busyMsg)}
                      onClick={() => handlePickHubPack(p)}
                    >
                      <strong>{p.title_zh}</strong>
                      <span>
                        {p.industry_name_zh} · {p.question_count} 题
                      </span>
                    </button>
                  ))}
                </div>
              </div>

              <div className="cp-pack-upload-zone">
                <div>
                  <div style={{ fontSize: 13.5, fontWeight: 500 }}>方式 2 · 上传本地 .ib-bank.json 文件</div>
                  <div style={{ fontSize: 12, color: 'var(--cp-text-muted, #787166)' }}>
                    {loadedSourceName ? `当前已载入：${loadedSourceName}` : '支持同行分享或自己导出的标准包（<= 15 MB）'}
                  </div>
                </div>
                <label className="ib-banks-btn ib-banks-btn-secondary" style={{ cursor: 'pointer' }}>
                  选择 .json 文件
                  <input
                    type="file"
                    accept=".json,.ib-bank.json,application/json"
                    style={{ display: 'none' }}
                    onChange={handleFileChange}
                  />
                </label>
              </div>

              <div>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
                  <span className="cp-pack-section-label" style={{ marginBottom: 0 }}>
                    方式 3 · 直接粘贴用你自己的 AI 生成的 JSON
                  </span>
                  <button
                    type="button"
                    className="ib-banks-btn ib-banks-btn-ghost"
                    data-testid="toggle-byo-ai-in-drawer"
                    onClick={() => setShowByoGuide((v) => !v)}
                  >
                    {showByoGuide ? '收起 AI 生成 Prompt ▴' : '获取 AI 生成 Prompt ▾'}
                  </button>
                </div>

                {showByoGuide ? (
                  <div style={{ marginBottom: 12 }}>
                    <ByoAiPromptCard compact />
                  </div>
                ) : null}

                <textarea
                  className="cp-pack-textarea"
                  data-testid="pack-drawer-json-textarea"
                  value={rawJson}
                  onChange={(e) => setRawJson(e.target.value)}
                  placeholder='直接粘贴 ChatGPT / Claude / DeepSeek 输出的 JSON（自动兼容 ```json 代码围栏）…'
                />
                <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
                  <button
                    type="button"
                    className="ib-banks-btn ib-banks-btn-secondary"
                    data-testid="pack-drawer-preview-json-btn"
                    disabled={!rawJson.trim() || Boolean(busyMsg)}
                    onClick={() => runDryRunOnText(rawJson, '粘贴的 JSON')}
                  >
                    校验并预览去重结果
                  </button>
                </div>
              </div>

              {busyMsg ? (
                <div className="cp-pack-preview-box" role="status">
                  <strong>{busyMsg}</strong>
                  {progress ? (
                    <span style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: 12 }}>
                      已处理 {progress.processed} / {progress.total} 题（新增 {progress.inserted} · 跳过 {progress.skipped}）
                    </span>
                  ) : null}
                </div>
              ) : null}

              {doneSummary ? (
                <div className="cp-pack-privacy-box" role="status" data-testid="pack-drawer-done-summary">
                  <strong>{doneSummary}</strong>
                </div>
              ) : null}

              {dryRun ? (
                <div className="cp-pack-preview-box" data-testid="pack-drawer-dry-run-box">
                  <strong>
                    预检通过：{String(dryRun.pack.title_zh || loadedSourceName)}（共 {dryRun.total_in_bundle} 题）
                  </strong>
                  <div style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: 12 }}>
                    {loadedBundle && loadedBundle.questions.length > 200
                      ? `分批无损写入（每批 100 题，已存在同题自动按 content_hash 幂等跳过）`
                      : `预计新增 ${dryRun.will_insert} 题 · 幂等跳过已存在 ${dryRun.will_skip} 题 · 0 LLM 消耗`}
                  </div>
                  <div className="ib-banks-subset-chips">
                    {dryRun.taxonomy.map((t) => {
                      const sel = selectedTopics.includes(t.key);
                      return (
                        <button
                          key={t.key}
                          type="button"
                          className={`ib-banks-subset-btn ${sel ? 'is-selected' : ''}`}
                          onClick={() =>
                            setSelectedTopics((prev) => {
                              const next = prev.includes(t.key)
                                ? prev.filter((x) => x !== t.key)
                                : [...prev, t.key];
                              return next.length ? next : prev;
                            })
                          }
                        >
                          {sel ? '✓ ' : ''}
                          {t.key} ({t.count})
                        </button>
                      );
                    })}
                  </div>
                  <div className="cp-pack-actions-row">
                    <button
                      type="button"
                      className="ib-banks-btn ib-banks-btn-primary"
                      data-testid="pack-drawer-commit-btn"
                      disabled={Boolean(busyMsg)}
                      onClick={handleCommitImport}
                    >
                      确认导入 {selectedCountEstimate} 题到当前工作台
                    </button>
                  </div>
                </div>
              ) : null}

              <div style={{ fontSize: 12.5, color: 'var(--cp-text-muted, #787166)' }}>
                想完整浏览各行业题库预览或下载离线文档？
                <Link to="/banks" style={{ color: 'var(--text-accent, #2A5568)', marginLeft: 4 }}>
                  前往多行业公开题库广场 →
                </Link>
              </div>
            </>
          ) : (
            <>
              <div>
                <div className="cp-pack-section-label">选择导出范围</div>
                <div className="ib-banks-subset-chips">
                  <button
                    type="button"
                    className={`ib-banks-subset-btn ${exportScope === 'mine' ? 'is-selected' : ''}`}
                    onClick={() => setExportScope('mine')}
                  >
                    我的私有与导入题
                  </button>
                  <button
                    type="button"
                    className={`ib-banks-subset-btn ${exportScope === 'all' ? 'is-selected' : ''}`}
                    onClick={() => setExportScope('all')}
                  >
                    当前工作台全部可见题
                  </button>
                  {selectedShortCodes.length > 0 ? (
                    <button
                      type="button"
                      className={`ib-banks-subset-btn ${exportScope === 'selected' ? 'is-selected' : ''}`}
                      onClick={() => setExportScope('selected')}
                    >
                      当前已勾选 ({selectedShortCodes.length} 题)
                    </button>
                  ) : null}
                </div>
              </div>

              <label className="ib-byo-field">
                <span>共享包标题（可选）</span>
                <input
                  type="text"
                  value={exportTitle}
                  onChange={(e) => setExportTitle(e.target.value)}
                  placeholder="例如：上海 AI 产品社招精选 30 题"
                />
              </label>

              <div className="cp-pack-privacy-box">
                <strong>自动脱敏与共享校验（默认强制开启）</strong>
                <span>✓ 彻底剥离考试作答记录、个人能力雷达、长期记忆与口述录音</span>
                <span>✓ 自动清洗脏企业备注并扫描拦截疑似 API Key / 邮箱 / 手机号</span>
                <span>✓ 保留完整题干、选项、Markdown 解析、Rubric 与能力模块标签</span>
              </div>

              <div className="cp-pack-actions-row">
                <button
                  type="button"
                  className="ib-banks-btn ib-banks-btn-secondary"
                  disabled={exportBusy}
                  onClick={() => handleExport('markdown_zip')}
                >
                  导出 Markdown 合集 (.zip)
                </button>
                <button
                  type="button"
                  className="ib-banks-btn ib-banks-btn-primary"
                  data-testid="pack-drawer-export-json-btn"
                  disabled={exportBusy}
                  onClick={() => handleExport('ib_bank_json')}
                >
                  {exportBusy ? '正在脱敏打包…' : '导出 .ib-bank.json 共享包'}
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
