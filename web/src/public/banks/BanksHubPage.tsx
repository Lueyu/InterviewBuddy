import React, { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useLocale } from '../../i18n';
import { PublicNavbar } from '../PublicChrome';
import { hasStoredAuthSession } from '../editorialTheme';
import '../public.css';
import './banks.css';
import ByoAiPromptCard from './ByoAiPromptCard';
import { BankPackImportSheet, InlinePackPreviewPanel } from './BankPackHubPanels';
import {
  fetchBankRegistry,
  fetchRemotePackBundle,
  importPackBundleChunked,
  type ChunkedImportProgress,
  type IbBankBundleJson,
} from './banksHubApi';
import {
  BANK_REGISTRY_FALLBACK,
  type BankRegistryPack,
  type BankRegistryPayload,
} from './registrySnapshot';

function fmtSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export default function BanksHubPage() {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [registry, setRegistry] = useState<BankRegistryPayload>(BANK_REGISTRY_FALLBACK);
  const [isFallback, setIsFallback] = useState(false);
  const [syncNonce, setSyncNonce] = useState(0);
  const [selectedIndustry, setSelectedIndustry] = useState<string>('all');
  const [search, setSearch] = useState('');
  const [expandedSlug, setExpandedSlug] = useState<string | null>(null);
  const [subsetBySlug, setSubsetBySlug] = useState<Record<string, string[]>>({});

  // Import modal sheet state (single layer, opaque surface)
  const [importPack, setImportPack] = useState<BankRegistryPack | null>(null);
  const [importTopics, setImportTopics] = useState<string[]>([]);
  const [importPhase, setImportPhase] = useState<'ready' | 'downloading' | 'importing' | 'done' | 'error'>('ready');
  const [importProgress, setImportProgress] = useState<ChunkedImportProgress | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [cachedBundles, setCachedBundles] = useState<Record<string, IbBankBundleJson>>({});

  useEffect(() => {
    const ac = new AbortController();
    fetchBankRegistry(ac.signal).then((res) => {
      if (ac.signal.aborted) return;
      setRegistry(res.registry);
      setIsFallback(res.isFallback);
    });
    return () => ac.abort();
  }, [syncNonce]);

  // Honor ?import=<slug> handoff after login or from agent-interview.icu
  useEffect(() => {
    const targetSlug = searchParams.get('import');
    if (!targetSlug) return;
    const found = registry.packs.find((p) => p.slug === targetSlug);
    if (!found) return;
    if (hasStoredAuthSession()) {
      openImportSheet(found);
      const next = new URLSearchParams(searchParams);
      next.delete('import');
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, registry.packs]);

  const filteredPacks = useMemo(() => {
    const q = search.trim().toLowerCase();
    return registry.packs.filter((p) => {
      if (selectedIndustry !== 'all' && p.industry_key !== selectedIndustry) return false;
      if (!q) return true;
      const hay = `${p.title_zh} ${p.title_en} ${p.summary_zh} ${p.industry_name_zh} ${p.taxonomy.map((t) => t.key).join(' ')}`.toLowerCase();
      return hay.includes(q);
    });
  }, [registry.packs, selectedIndustry, search]);

  const flagshipPack = useMemo(() => {
    if (search.trim()) return null;
    if (selectedIndustry !== 'all' && selectedIndustry !== 'tech_ai') return null;
    return filteredPacks.find((p) => p.featured) || null;
  }, [filteredPacks, selectedIndustry, search]);

  const gridPacks = useMemo(
    () => (flagshipPack ? filteredPacks.filter((p) => p.slug !== flagshipPack.slug) : filteredPacks),
    [filteredPacks, flagshipPack],
  );

  const selectedIndustryMeta = useMemo(
    () => registry.industries.find((i) => i.key === selectedIndustry) || null,
    [registry.industries, selectedIndustry],
  );

  const getSelectedTopicsForPack = (pack: BankRegistryPack): string[] => {
    const existing = subsetBySlug[pack.slug];
    return existing && existing.length ? existing : pack.taxonomy.map((t) => t.key);
  };

  const toggleSubsetTopic = (pack: BankRegistryPack, topicKey: string) => {
    const current = getSelectedTopicsForPack(pack);
    const next = current.includes(topicKey)
      ? current.filter((k) => k !== topicKey)
      : [...current, topicKey];
    if (next.length === 0) return; // keep at least 1 topic selected
    setSubsetBySlug((prev) => ({ ...prev, [pack.slug]: next }));
  };

  function openImportSheet(pack: BankRegistryPack, topics?: string[]) {
    if (!hasStoredAuthSession()) {
      navigate(`/login?next=${encodeURIComponent(`/banks?import=${pack.slug}`)}`);
      return;
    }
    setImportPack(pack);
    setImportTopics(topics && topics.length ? topics : getSelectedTopicsForPack(pack));
    setImportPhase('ready');
    setImportProgress(null);
    setImportError(null);
  }

  async function runPackImport() {
    if (!importPack) return;
    setImportError(null);
    try {
      let bundle = cachedBundles[importPack.slug];
      if (!bundle) {
        setImportPhase('downloading');
        bundle = await fetchRemotePackBundle(importPack);
        setCachedBundles((prev) => ({ ...prev, [importPack.slug]: bundle }));
      }
      setImportPhase('importing');
      const allTopicKeys = importPack.taxonomy.map((t) => t.key);
      const isSubset = importTopics.length > 0 && importTopics.length < allTopicKeys.length;
      const result = await importPackBundleChunked(bundle, {
        selectedTopics: isSubset ? importTopics : undefined,
        onProgress: (p) => setImportProgress(p),
      });
      setImportProgress({
        processed: result.selected_count,
        total: result.selected_count,
        inserted: result.inserted,
        skipped: result.skipped,
        updated: result.updated,
      });
      setImportPhase('done');
    } catch (err) {
      setImportPhase('error');
      setImportError(err instanceof Error ? err.message : text('导入失败，请稍后重试。', 'Import failed.'));
    }
  }

  const jumpToWorkspaceImport = () => {
    const dest = '/library/questions?pack_drawer=import';
    if (hasStoredAuthSession()) navigate(dest);
    else navigate(`/login?next=${encodeURIComponent(dest)}`);
  };

  const jumpToWorkspaceExport = () => {
    const dest = '/library/questions?pack_drawer=export';
    if (hasStoredAuthSession()) navigate(dest);
    else navigate(`/login?next=${encodeURIComponent(dest)}`);
  };

  const expandedPack = useMemo(
    () => registry.packs.find((p) => p.slug === expandedSlug) || null,
    [registry.packs, expandedSlug],
  );

  return (
    <div className="ib-ed-root ib-banks-page" data-testid="ib-banks-hub-page">
      <PublicNavbar activeSection="banks" />

      <main className="ib-banks-main">
        <section className="ib-banks-hero">
          <div className="ib-banks-hero-copy">
            <h1>{text('多行业公开题库广场', 'Multi-Industry Question Bank Hub')}</h1>
            <p>
              {text(
                '按职业方向汇聚结构化共享题库，支持在线样题预览、离线下载，或零 LLM 消耗一键无损导入 InterviewBuddy 工作台。',
                'Browse curated structured interview banks by industry. Preview samples, download offline bundles, or one-click import into InterviewBuddy with zero LLM cost.',
              )}
            </p>
          </div>
          <div className="ib-banks-hero-actions">
            <a href="#byo-ai-guide" className="ib-banks-btn ib-banks-btn-secondary">
              {text('用自己的 AI 生成行业题库', 'Generate with Your AI')}
            </a>
            <button type="button" className="ib-banks-btn ib-banks-btn-secondary" onClick={jumpToWorkspaceExport}>
              {text('导出并分享你的题库', 'Export & Share Bank')}
            </button>
          </div>
        </section>

        {isFallback ? (
          <div className="ib-banks-degraded-banner" role="status" data-testid="ib-banks-fallback-banner">
            <span>
              {text(
                `当前展示内置目录快照（${registry.generated_at.slice(0, 10)}），远端目录同步暂不可达，仍可直接浏览或下载。`,
                `Showing built-in catalog snapshot (${registry.generated_at.slice(0, 10)}). Remote catalog is temporarily unreachable.`,
              )}
            </span>
            <button
              type="button"
              className="ib-banks-btn ib-banks-btn-secondary"
              onClick={() => setSyncNonce((n) => n + 1)}
            >
              {text('重试同步远端', 'Retry Sync')}
            </button>
          </div>
        ) : null}

        <section className="ib-banks-filter-bar" aria-label={text('行业分类筛选', 'Industry filters')}>
          <div className="ib-banks-pill-rail" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={selectedIndustry === 'all'}
              className={`ib-banks-pill ${selectedIndustry === 'all' ? 'is-active' : ''}`}
              data-testid="ib-industry-tab-all"
              onClick={() => setSelectedIndustry('all')}
            >
              {text(`全部行业 (${registry.packs.length})`, `All Industries (${registry.packs.length})`)}
            </button>
            {registry.industries.map((ind) => (
              <button
                key={ind.key}
                type="button"
                role="tab"
                aria-selected={selectedIndustry === ind.key}
                className={`ib-banks-pill ${selectedIndustry === ind.key ? 'is-active' : ''} ${
                  ind.status === 'community_open' && selectedIndustry !== ind.key ? 'is-muted' : ''
                }`}
                data-testid={`ib-industry-tab-${ind.key}`}
                onClick={() => setSelectedIndustry(ind.key)}
              >
                {english ? ind.name_en : ind.name_zh}
                {ind.status === 'active'
                  ? ` · ${ind.pack_count}`
                  : text(' · 共建中', ' · Open')}
              </button>
            ))}
          </div>
          <input
            type="search"
            className="ib-banks-search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={text('筛选题库包 / 技能标签…', 'Filter packs or topics…')}
            aria-label={text('筛选题库包', 'Filter question packs')}
          />
        </section>

        {flagshipPack ? (
          <section className="ib-banks-flagship" data-testid="ib-flagship-pack-card">
            <div>
              <div className="ib-banks-meta-line">
                <span className="ib-banks-tag">{english ? flagshipPack.industry_name_en : flagshipPack.industry_name_zh}</span>
                <span className="ib-banks-mono-meta">
                  {english ? flagshipPack.badge_en : flagshipPack.badge_zh} · ib-bank/v1 ·{' '}
                  {flagshipPack.updated_at.slice(0, 10)} · {flagshipPack.license}
                </span>
              </div>
              <h2>{english ? flagshipPack.title_en : flagshipPack.title_zh}</h2>
              <p>{english ? flagshipPack.summary_en : flagshipPack.summary_zh}</p>
              <div className="ib-banks-stats-row">
                <span>
                  <strong>{flagshipPack.question_count}</strong>
                  {text('题全量无损', 'questions')}
                </span>
                <span>
                  <strong>{flagshipPack.taxonomy.length}</strong>
                  {text('大能力支柱（支持子集导入）', 'pillars (subset import)')}
                </span>
                <span>
                  <strong>{fmtSize(flagshipPack.gzip_bytes)}</strong>
                  {text('压缩传输', 'gzip')}
                </span>
                <span>
                  <strong>0 LLM</strong>
                  {text('毫秒幂等入库', 'lossless import')}
                </span>
              </div>
            </div>
            <div className="ib-banks-flagship-actions">
              <button
                type="button"
                className="ib-banks-btn ib-banks-btn-primary ib-banks-btn-lg"
                data-testid="ib-flagship-import-btn"
                onClick={() => openImportSheet(flagshipPack)}
              >
                {text('一键导入到工作台', 'Import to Workspace')}
              </button>
              <a
                className="ib-banks-btn ib-banks-btn-secondary"
                href={flagshipPack.download_json_url}
                download={`${flagshipPack.slug}.ib-bank.json`}
              >
                {text(`下载 .ib-bank.json (${fmtSize(flagshipPack.json_bytes)})`, `Download .ib-bank.json`)}
              </a>
              <a
                className="ib-banks-btn ib-banks-btn-secondary"
                href={flagshipPack.download_markdown_url}
                download={`${flagshipPack.slug}-markdown.zip`}
              >
                {text(`下载 Markdown 分卷 (${fmtSize(flagshipPack.markdown_zip_bytes)})`, `Download Markdown (.zip)`)}
              </a>
              <button
                type="button"
                className="ib-banks-btn ib-banks-btn-ghost"
                onClick={() => setExpandedSlug((prev) => (prev === flagshipPack.slug ? null : flagshipPack.slug))}
              >
                {expandedSlug === flagshipPack.slug
                  ? text('收起支柱预览 ▴', 'Hide Preview ▴')
                  : text('按支柱勾选子集 / 预览样题 ▾', 'Select Pillars & Preview ▾')}
              </button>
              {flagshipPack.portal_url ? (
                <a
                  className="ib-banks-btn ib-banks-btn-ghost"
                  href={flagshipPack.portal_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {text('去 agent-interview.icu 在线精读 ↗', 'Read Full Encyclopedia on agent-interview.icu ↗')}
                </a>
              ) : null}
            </div>
          </section>
        ) : null}

        {expandedPack && expandedPack.slug === flagshipPack?.slug ? (
          <InlinePackPreviewPanel
            pack={expandedPack}
            selectedTopics={getSelectedTopicsForPack(expandedPack)}
            onToggleTopic={(k) => toggleSubsetTopic(expandedPack, k)}
            onImport={() => openImportSheet(expandedPack, getSelectedTopicsForPack(expandedPack))}
            english={english}
          />
        ) : null}

        {selectedIndustryMeta?.status === 'community_open' && gridPacks.length === 0 ? (
          <section className="ib-banks-community-empty" data-testid="ib-community-industry-empty">
            <div>
              <h3>
                {text(
                  `「${selectedIndustryMeta.name_zh}」公开题库正在共建中`,
                  `${selectedIndustryMeta.name_en} is open for community packs`,
                )}
              </h3>
              <p>
                {text(
                  '你可以直接用下方「AI 一键生成 Prompt」在 2 分钟内生成一套该行业的高质量题库包导入自己工作台，整理后也可导出共享给同行。',
                  'Use the AI Prompt Generator below to create a tailored bank in 2 minutes, import it to your workspace, and optionally share it back.',
                )}
              </p>
            </div>
            <a href="#byo-ai-guide" className="ib-banks-btn ib-banks-btn-primary">
              {text('立即生成该行业题库包 ↓', 'Generate Now ↓')}
            </a>
          </section>
        ) : null}

        {gridPacks.length > 0 ? (
          <section className="ib-banks-grid" aria-label={text('精选行业题库包', 'Curated industry packs')}>
            {gridPacks.map((pack) => {
              const isOpen = expandedSlug === pack.slug;
              return (
                <article key={pack.slug} className="ib-banks-card" data-testid={`ib-pack-card-${pack.slug}`}>
                  <div className="ib-banks-card-top">
                    <span className="ib-banks-tag">{english ? pack.industry_name_en : pack.industry_name_zh}</span>
                    <span className="ib-banks-mono-meta">
                      {pack.question_count} {text('题', 'qs')} · {fmtSize(pack.json_bytes)}
                    </span>
                  </div>
                  <h3>{english ? pack.title_en : pack.title_zh}</h3>
                  <p className="ib-banks-card-desc">{english ? pack.summary_en : pack.summary_zh}</p>
                  <div className="ib-banks-card-actions">
                    <button
                      type="button"
                      className="ib-banks-btn ib-banks-btn-primary"
                      onClick={() => openImportSheet(pack)}
                    >
                      {text('一键导入', 'Import')}
                    </button>
                    <a
                      className="ib-banks-btn ib-banks-btn-secondary"
                      href={pack.download_json_url}
                      download={`${pack.slug}.ib-bank.json`}
                    >
                      {text('下载 .json', 'JSON')}
                    </a>
                    <a
                      className="ib-banks-btn ib-banks-btn-secondary"
                      href={pack.download_markdown_url}
                      download={`${pack.slug}-markdown.zip`}
                    >
                      {text('Markdown', 'MD')}
                    </a>
                    <button
                      type="button"
                      className="ib-banks-btn ib-banks-btn-ghost"
                      aria-expanded={isOpen}
                      onClick={() => setExpandedSlug(isOpen ? null : pack.slug)}
                    >
                      {isOpen ? text('收起 ▴', 'Hide ▴') : text('预览样题 ▾', 'Preview ▾')}
                    </button>
                  </div>
                </article>
              );
            })}
          </section>
        ) : null}

        {expandedPack && expandedPack.slug !== flagshipPack?.slug ? (
          <InlinePackPreviewPanel
            pack={expandedPack}
            selectedTopics={getSelectedTopicsForPack(expandedPack)}
            onToggleTopic={(k) => toggleSubsetTopic(expandedPack, k)}
            onImport={() => openImportSheet(expandedPack, getSelectedTopicsForPack(expandedPack))}
            english={english}
          />
        ) : null}

        <div id="byo-ai-guide">
          <ByoAiPromptCard english={english} onJumpToPasteImport={jumpToWorkspaceImport} />
        </div>

        <section className="ib-banks-footer-strip">
          <div>
            <strong>{text('共建多行业共享生态', 'Share Your Industry Bank')}</strong>
            <div className="ib-banks-mono-meta" style={{ marginTop: 4 }}>
              {text(
                '在工作台勾选题目脱敏导出 .ib-bank.json，可直接发给同行无损导入，或提交 PR 审核收录进公开广场。',
                'Export redacted .ib-bank.json from your workspace to share with peers or submit via PR.',
              )}
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <button type="button" className="ib-banks-btn ib-banks-btn-secondary" onClick={jumpToWorkspaceImport}>
              {text('打开工作台导入抽屉', 'Open Workspace Importer')}
            </button>
            <Link to="/docs" className="ib-banks-btn ib-banks-btn-ghost">
              {text('查看文档中心 →', 'Read Docs →')}
            </Link>
          </div>
        </section>
      </main>

      {importPack ? (
        <BankPackImportSheet
          pack={importPack}
          topics={importTopics}
          phase={importPhase}
          progress={importProgress}
          error={importError}
          english={english}
          onToggleTopic={(key) =>
            setImportTopics((prev) => {
              const next = prev.includes(key) ? prev.filter((x) => x !== key) : [...prev, key];
              return next.length ? next : prev;
            })
          }
          onConfirmImport={runPackImport}
          onClose={() => setImportPack(null)}
          onGoWorkspace={() => navigate('/library/questions')}
        />
      ) : null}
    </div>
  );
}
