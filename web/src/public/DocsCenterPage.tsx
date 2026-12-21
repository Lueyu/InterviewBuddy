import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useNavigationType, useParams } from 'react-router-dom';
import { useDialogFocusTrap } from '../interview/kit/useDialogFocusTrap';
import { useIsMobile, useMobileKeyboardOpen } from '../interview/mobile/useMobileViewport';
import { useLocale } from '../i18n';
import { DOC_GUIDES, searchDocsCatalog, type DocGuide, type LocalizedText } from './docsContent';
import { EdgeCloudArchDiagram, SearchIcon } from './EditorialArtwork';
import { OsCommandTerminal, PublicNavbar } from './PublicChrome';
import { useEditorialTheme } from './editorialTheme';
import './public.css';

export default function DocsCenterPage() {
  const { slug } = useParams<{ slug?: string }>();
  const navigate = useNavigate();
  const locale = useLocale();
  const english = locale === 'en';
  const [theme] = useEditorialTheme();
  const isMobile = useIsMobile();
  useMobileKeyboardOpen(isMobile);

  const pick = (item: LocalizedText) => (english ? item.en : item.zh);
  const text = (zh: string, en: string) => (english ? en : zh);

  const activeGuide: DocGuide = useMemo(() => {
    return DOC_GUIDES.find((g) => g.slug === slug) ?? DOC_GUIDES[0];
  }, [slug]);

  const currentIdx = DOC_GUIDES.findIndex((g) => g.slug === activeGuide.slug);
  const prevGuide = currentIdx > 0 ? DOC_GUIDES[currentIdx - 1] : null;
  const nextGuide = currentIdx >= 0 && currentIdx < DOC_GUIDES.length - 1 ? DOC_GUIDES[currentIdx + 1] : null;

  // Cmd/Ctrl+K Instant Search Modal
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [selectedHitIdx, setSelectedHitIdx] = useState(0);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const searchPanelRef = useRef<HTMLDivElement>(null);
  const skipRestoreRef = useRef(false);
  const articleRef = useRef<HTMLElement>(null);
  const location = useLocation();
  const navigation = useNavigationType();

  useDialogFocusTrap({
    open: searchOpen,
    containerRef: searchPanelRef,
    initialFocusRef: searchInputRef,
    skipRestoreRef,
    onClose: () => setSearchOpen(false),
  });

  useEffect(() => {
    const section = activeGuide.sections.find((item) => '#' + item.id === location.hash);
    if (section) {
      const target = articleRef.current?.querySelector<HTMLElement>('#' + section.id);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'start' });
    } else if (navigation !== 'POP') {
      articleRef.current?.scrollIntoView({ block: 'start' });
    }
  }, [activeGuide, location.hash, location.key, navigation]);

  const hits = useMemo(() => searchDocsCatalog(query, english), [query, english]);

  useEffect(() => {
    setSelectedHitIdx(0);
  }, [query, searchOpen, english]);

  useEffect(() => {
    searchPanelRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [selectedHitIdx, query]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearchOpen((prev) => !prev);
        return;
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const selectSearchHit = (index: number) => {
    const hit = hits[index];
    if (!hit) return;
    skipRestoreRef.current = true;
    setSearchOpen(false);
    setQuery('');
    navigate(`/docs/${hit.slug}#${hit.sectionId}`);
  };

  const handleModalKeyDown = (event: React.KeyboardEvent) => {
    if (event.nativeEvent?.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setSelectedHitIdx((prev) => (hits.length ? (prev + 1) % hits.length : 0));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setSelectedHitIdx((prev) => (hits.length ? (prev - 1 + hits.length) % hits.length : 0));
    } else if (event.key === 'Enter' && (!event.target || event.target === searchInputRef.current)) {
      event.preventDefault();
      selectSearchHit(selectedHitIdx);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      setSearchOpen(false);
    }
  };

  return (
    <div className="ib-ed-root" data-ib-theme={theme} data-testid="ib-docs-center">
      <div className="ib-ed-grain" aria-hidden="true" />
      <PublicNavbar activeSection="docs" onOpenDocSearch={() => setSearchOpen(true)} />

      <div className="ib-docs-shell">
        {/* Left Column: Sticky Documentation Guide Sidebar */}
        <aside className="ib-docs-sidebar" aria-label={text('文档目录', 'Documentation guides')}>
          <button
            type="button"
            className="ib-docs-rail-search"
            data-testid="ib-docs-rail-search"
            onClick={() => setSearchOpen(true)}
          >
            <SearchIcon size={13} />
            <span>{text('搜索文档', 'Search docs')}</span>
            <kbd>Ctrl+K</kbd>
          </button>

          {DOC_GUIDES.map((guide) => {
            const active = guide.slug === activeGuide.slug;
            return (
              <Link
                key={guide.slug}
                to={`/docs/${guide.slug}`}
                data-testid={`ib-docs-nav-${guide.slug}`}
                aria-current={active ? 'page' : undefined}
                className={`ib-docs-nav-item ${active ? 'is-active' : ''}`}
              >
                <span>{pick(guide.shortTitle)}</span>
              </Link>
            );
          })}

          <div style={{ marginTop: '14px', paddingTop: '14px', borderTop: '1px solid var(--border-hairline)' }}>
            <Link to="/welcome" className="ib-docs-toc-link">
              {text('← 返回产品首页', '← Back to Product Home')}
            </Link>
          </div>
        </aside>

        <main ref={articleRef} className="ib-docs-article">
          <nav className="ib-docs-mobile-bar" aria-label={text('文档目录', 'Documentation guides')}>
            {DOC_GUIDES.map((guide) => (
              <Link
                key={guide.slug}
                to={`/docs/${guide.slug}`}
                className={`ib-ed-scrub-pill ${guide.slug === activeGuide.slug ? 'is-active' : ''}`}
                aria-current={guide.slug === activeGuide.slug ? 'page' : undefined}
                aria-label={pick(guide.shortTitle)}
              >
                {pick(guide.tab)}
              </Link>
            ))}
            <button
              type="button"
              className="ib-ed-locale-btn"
              aria-label={text('搜索文档', 'Search docs')}
              onClick={() => setSearchOpen(true)}
            >
              <SearchIcon size={16} />
              <span>{text('搜索文档', 'Search docs')}</span>
            </button>
          </nav>

          <h1>{pick(activeGuide.title)}</h1>
          <p className="ib-docs-lead">{pick(activeGuide.lead)}</p>

          {activeGuide.sections.map((sec) => (
            <section key={sec.id} id={sec.id} tabIndex={-1} className="ib-docs-section">
              <h2>{pick(sec.heading)}</h2>
              {sec.paragraphs.map((p, idx) => (
                <p key={idx}>{pick(p)}</p>
              ))}

              {sec.diagram === 'edge-cloud-arch' && <EdgeCloudArchDiagram english={english} />}

              {sec.bullets && (
                <ul className="ib-docs-bullets">
                  {sec.bullets.map((b, idx) => (
                    <li key={idx}>{pick(b)}</li>
                  ))}
                </ul>
              )}

              {sec.table && (
                <table className="ib-docs-table">
                  <thead>
                    <tr>
                      {sec.table.headers.map((h, idx) => (
                        <th key={idx}>{pick(h)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {sec.table.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {row.map((cell, cIdx) => (
                          <td key={cIdx}>{pick(cell)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              {sec.codeBlock && (
                <div className="ib-ed-code-box" style={{ margin: '14px 0' }}>
                  <div className="ib-ed-code-head">
                    <span>{sec.codeBlock.label}</span>
                  </div>
                  <pre className="ib-ed-code-pre">
                    <code>{sec.codeBlock.code}</code>
                  </pre>
                </div>
              )}

              {sec.command && (
                <OsCommandTerminal
                  testIdPrefix={`ib-doc-cmd-${sec.command.id}`}
                  title={pick(sec.command.title)}
                  npx={sec.command.npx}
                  uvx={sec.command.uvx}
                  powershell={sec.command.powershell}
                  posix={sec.command.posix}
                />
              )}

              {sec.callout && <div className="ib-docs-callout">{pick(sec.callout)}</div>}
            </section>
          ))}

          {/* Chapter Pagination Footer */}
          <nav
            className="ib-docs-pagination"
            aria-label={text('上下章节切换', 'Chapter pagination')}
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              gap: '12px',
              paddingTop: '20px',
              borderTop: '1px solid var(--border-hairline)',
            }}
          >
            {prevGuide ? (
              <Link to={`/docs/${prevGuide.slug}`} className="ib-ed-btn-ghost">
                ← {prevGuide.order} · {pick(prevGuide.shortTitle)}
              </Link>
            ) : (
              <Link to="/welcome" className="ib-ed-btn-ghost">
                {text('← 返回产品首页', '← Product Home')}
              </Link>
            )}
            {nextGuide ? (
              <Link to={`/docs/${nextGuide.slug}`} className="ib-ed-btn-ghost">
                {nextGuide.order} · {pick(nextGuide.shortTitle)} →
              </Link>
            ) : (
              <Link to="/login" className="ib-ed-btn-primary">
                {text('进入费曼伴学工作台 →', 'Enter Feynman Workspace →')}
              </Link>
            )}
          </nav>
        </main>

        {/* Right Column: 220px Sticky On-This-Page TOC */}
        <aside className="ib-docs-toc" aria-label={text('本页目录', 'On this page')}>
          <div className="ib-docs-toc-title">{text('本页目录', 'On This Page')}</div>
          <ul className="ib-docs-toc-list">
            {activeGuide.sections.map((sec) => (
              <li key={sec.id}>
                <a href={`#${sec.id}`} className="ib-docs-toc-link">
                  {pick(sec.heading)}
                </a>
              </li>
            ))}
          </ul>
        </aside>
      </div>

      {/* 100% Opaque Cmd/Ctrl+K Instant Search Modal */}
      {searchOpen && (
        <div
          className="ib-cmdk-scrim"
          data-testid="ib-docs-cmdk-scrim"
          onClick={(e) => {
            if (e.target === e.currentTarget) setSearchOpen(false);
          }}
        >
          <div
            ref={searchPanelRef}
            className="ib-cmdk-modal"
            role="dialog"
            aria-modal="true"
            aria-label={text('检索工程文档', 'Search engineering docs')}
            data-testid="ib-docs-cmdk-modal"
            onKeyDown={handleModalKeyDown}
          >
            <div className="ib-cmdk-input-row">
              <SearchIcon size={15} />
              <input
                ref={searchInputRef}
                type="text"
                role="combobox"
                aria-label={text('搜索文档', 'Search docs')}
                aria-controls="doc-search-options"
                aria-expanded={true}
                aria-activedescendant={hits.length ? `doc-option-${selectedHitIdx}` : undefined}
                value={query}
                data-testid="ib-docs-cmdk-input"
                className="ib-cmdk-input"
                placeholder={text(
                  '搜索 CLI 命令、本地插件、语音伴学、自托管…',
                  'Search CLI commands, local plugins, voice study, self-hosting…',
                )}
                onChange={(e) => setQuery(e.target.value)}
              />
              <button
                type="button"
                aria-label={text('关闭搜索', 'Close search')}
                className="ib-cmdk-esc"
                data-testid="ib-docs-cmdk-esc"
                onClick={() => setSearchOpen(false)}
              >
                <span className="ib-ed-hide-mobile">ESC</span>
                <span className="ib-ed-show-mobile">{text('关闭', 'Close')}</span>
              </button>
            </div>

            <div id="doc-search-options" className="ib-cmdk-results" role="listbox" aria-label={text('搜索结果', 'Results')} data-testid="ib-docs-cmdk-results">
              {hits.length === 0 ? (
                <div style={{ padding: '18px 14px', fontSize: '13px', color: 'var(--text-muted)' }}>
                  {text('未匹配到相关文档章节，请尝试其他关键词。', 'No matching guide sections found.')}
                </div>
              ) : (
                hits.map((hit, idx) => (
                  <button
                    key={`${hit.slug}:${hit.sectionId}`}
                    type="button"
                    role="option"
                    id={`doc-option-${idx}`}
                      tabIndex={-1}
                      aria-selected={idx === selectedHitIdx}
                    data-testid={`ib-docs-cmdk-hit-${idx}`}
                    className={`ib-cmdk-item ${idx === selectedHitIdx ? 'is-selected' : ''}`}
                    onMouseEnter={() => setSelectedHitIdx(idx)}
                    onClick={() => selectSearchHit(idx)}
                  >
                    <span className="ib-cmdk-item-title">
                      {hit.guideTitle} → {hit.sectionHeading}
                    </span>
                    <span className="ib-cmdk-item-sub">{hit.snippet}</span>
                  </button>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
