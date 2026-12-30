import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useNavigationType, useParams } from 'react-router-dom';
import { useDialogFocusTrap } from '../interview/kit/useDialogFocusTrap';
import { useIsMobile, useMobileKeyboardOpen } from '../interview/mobile/useMobileViewport';
import { useLocale } from '../i18n';
import {
  DOC_GROUPS,
  DOC_GUIDES,
  getDocGroupLabel,
  resolveDocGuide,
  searchDocsCatalog,
  type DocGuide,
  type DocSearchHit,
  type LocalizedText,
} from './docsContent';
import {
  CopyableCodeBlock,
  DocsCalloutBox,
  DocsTable,
  FaqAccordionList,
  PathCardGrid,
  StepList,
  TrackSwitcher,
} from './docs/DocsSectionBlocks';
import {
  AnchorLinkIcon,
  ChevronDownIcon,
  CloseIcon,
  LearningLoopDiagram,
} from './docs/DocsVisuals';
import { CheckIcon, EdgeCloudArchDiagram, SearchIcon } from './EditorialArtwork';
import { OsCommandTerminal, PublicNavbar } from './PublicChrome';
import { useEditorialTheme } from './editorialTheme';
import './public.css';
import './docs/docs.css';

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

  const activeGuide: DocGuide = useMemo(() => resolveDocGuide(slug), [slug]);
  const activeGroupLabel = getDocGroupLabel(activeGuide.groupId, english);

  const currentIdx = DOC_GUIDES.findIndex((g) => g.slug === activeGuide.slug);
  const prevGuide = currentIdx > 0 ? DOC_GUIDES[currentIdx - 1] : null;
  const nextGuide = currentIdx >= 0 && currentIdx < DOC_GUIDES.length - 1 ? DOC_GUIDES[currentIdx + 1] : null;

  // Scroll-Spy Active Heading & Copyable Section Anchor
  const [activeSectionId, setActiveSectionId] = useState<string>(activeGuide.sections[0]?.id ?? '');
  const [copiedAnchorId, setCopiedAnchorId] = useState<string | null>(null);

  // Mobile Grouped Chapter Drawer
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawerPanelRef = useRef<HTMLDivElement>(null);
  const drawerCloseRef = useRef<HTMLButtonElement>(null);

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

  useDialogFocusTrap({
    open: drawerOpen,
    containerRef: drawerPanelRef,
    initialFocusRef: drawerCloseRef,
    onClose: () => setDrawerOpen(false),
  });

  useEffect(() => {
    setDrawerOpen(false);
  }, [activeGuide.slug, location.hash]);

  useEffect(() => {
    const hashSection = activeGuide.sections.find((item) => '#' + item.id === location.hash);
    if (hashSection) {
      setActiveSectionId(hashSection.id);
      const target = articleRef.current?.querySelector<HTMLElement>('#' + hashSection.id);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'start' });
    } else {
      setActiveSectionId(activeGuide.sections[0]?.id ?? '');
      if (navigation !== 'POP') {
        articleRef.current?.scrollIntoView({ block: 'start' });
      }
    }
  }, [activeGuide, location.hash, location.key, navigation]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof IntersectionObserver === 'undefined') return;
    const container = articleRef.current;
    if (!container || typeof container.querySelectorAll !== 'function') return;
    const sections = Array.from(container.querySelectorAll<HTMLElement>('section[id]'));
    if (sections.length === 0) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible[0]?.target.id) {
          setActiveSectionId(visible[0].target.id);
        }
      },
      { rootMargin: '-84px 0px -65% 0px', threshold: 0 },
    );
    for (const sec of sections) observer.observe(sec);
    return () => observer.disconnect();
  }, [activeGuide.slug]);

  const hits = useMemo(() => searchDocsCatalog(query, english), [query, english]);

  const groupedHits = useMemo(() => {
    const groups: Array<{ groupLabel: string; items: Array<{ hit: DocSearchHit; flatIndex: number }> }> = [];
    const byLabel = new Map<string, Array<{ hit: DocSearchHit; flatIndex: number }>>();
    hits.forEach((hit, flatIndex) => {
      let bucket = byLabel.get(hit.groupLabel);
      if (!bucket) {
        bucket = [];
        byLabel.set(hit.groupLabel, bucket);
        groups.push({ groupLabel: hit.groupLabel, items: bucket });
      }
      bucket.push({ hit, flatIndex });
    });
    return groups;
  }, [hits]);

  useEffect(() => {
    setSelectedHitIdx(0);
  }, [query, searchOpen, english]);

  useEffect(() => {
    const resultsEl = searchPanelRef.current?.querySelector<HTMLElement>('.ib-cmdk-results');
    if (selectedHitIdx === 0 && resultsEl) {
      resultsEl.scrollTop = 0;
      return;
    }
    searchPanelRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [selectedHitIdx, query]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setDrawerOpen(false);
        setSearchOpen((prev) => !prev);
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

  const handleCopyAnchor = async (sectionId: string) => {
    const clipboard = globalThis.navigator?.clipboard;
    if (!clipboard?.writeText) return;
    const origin = globalThis.window?.location?.origin ?? 'https://www.interview-buddy.com';
    const url = `${origin}/docs/${activeGuide.slug}#${sectionId}`;
    try {
      await clipboard.writeText(url);
      setCopiedAnchorId(sectionId);
      setTimeout(() => setCopiedAnchorId((cur) => (cur === sectionId ? null : cur)), 1600);
    } catch {
      /* Clipboard optional; hash navigation still works */
    }
  };

  const renderGroupedNavigation = (testIdPrefix: string, onSelect?: () => void) => (
    <div className="ib-docs-nav-groups">
      {DOC_GROUPS.map((group) => {
        const guidesInGroup = DOC_GUIDES.filter((g) => g.groupId === group.id);
        return (
          <div key={group.id} className="ib-docs-nav-group">
            <div className="ib-docs-sidebar-group-title">{pick(group.label)}</div>
            <div className="ib-docs-nav-group-items">
              {guidesInGroup.map((guide) => {
                const active = guide.slug === activeGuide.slug;
                return (
                  <Link
                    key={guide.slug}
                    to={`/docs/${guide.slug}`}
                    data-testid={`${testIdPrefix}-${guide.slug}`}
                    aria-current={active ? 'page' : undefined}
                    className={`ib-docs-nav-item ${active ? 'is-active' : ''}`}
                    onClick={onSelect}
                  >
                    <span>{pick(guide.shortTitle)}</span>
                  </Link>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );

  return (
    <div className="ib-ed-root" data-ib-theme={theme} data-testid="ib-docs-center">
      <div className="ib-ed-grain" aria-hidden="true" />
      <PublicNavbar activeSection="docs" onOpenDocSearch={() => setSearchOpen(true)} />

      <div className="ib-docs-shell">
        {/* Left Column: Sticky Grouped Documentation Sidebar */}
        <aside className="ib-docs-sidebar" aria-label={text('文档目录', 'Documentation guides')}>
          <button
            type="button"
            className="ib-docs-rail-search"
            data-testid="ib-docs-rail-search"
            onClick={() => setSearchOpen(true)}
          >
            <SearchIcon size={13} />
            <span>{text('搜索文档…', 'Search docs…')}</span>
            <kbd>Ctrl+K</kbd>
          </button>

          {renderGroupedNavigation('ib-docs-nav')}

          <div className="ib-docs-sidebar-foot">
            <Link to="/welcome" className="ib-docs-toc-link">
              {text('← 返回产品首页', '← Back to Product Home')}
            </Link>
          </div>
        </aside>

        <main ref={articleRef} className="ib-docs-article">
          {/* Mobile Single-Row 44px Chapter Bar (zero multi-row pill bloat at 360px/390px) */}
          <div className="ib-docs-mobile-bar" aria-label={text('文档目录与检索', 'Documentation navigation')}>
            <button
              type="button"
              className="ib-docs-mobile-trigger"
              data-testid="ib-docs-mobile-drawer-trigger"
              aria-expanded={drawerOpen}
              aria-controls="ib-docs-mobile-drawer"
              onClick={() => setDrawerOpen(true)}
            >
              <span className="ib-docs-mobile-trigger-copy">
                <span className="ib-docs-mobile-group">{activeGroupLabel}</span>
                <span className="ib-docs-mobile-sep" aria-hidden="true">·</span>
                <span className="ib-docs-mobile-chapter">{pick(activeGuide.shortTitle)}</span>
              </span>
              <ChevronDownIcon size={14} rotated={drawerOpen} />
            </button>
            <button
              type="button"
              className="ib-docs-mobile-search-btn"
              data-testid="ib-docs-mobile-search-btn"
              aria-label={text('搜索文档', 'Search docs')}
              onClick={() => setSearchOpen(true)}
            >
              <SearchIcon size={16} />
            </button>
          </div>

          <div className="ib-docs-eyebrow">
            {activeGroupLabel} · {activeGuide.order}
          </div>
          <h1>{pick(activeGuide.title)}</h1>
          <p className="ib-docs-lead">{pick(activeGuide.lead)}</p>

          {activeGuide.sections.map((sec) => (
            <section key={sec.id} id={sec.id} tabIndex={-1} className="ib-docs-section">
              <div className="ib-docs-section-head">
                <h2>{pick(sec.heading)}</h2>
                <a
                  href={`#${sec.id}`}
                  className="ib-docs-anchor-btn"
                  aria-label={text(`复制章节链接：${pick(sec.heading)}`, `Copy link to ${pick(sec.heading)}`)}
                  onClick={() => void handleCopyAnchor(sec.id)}
                >
                  {copiedAnchorId === sec.id ? <CheckIcon size={13} /> : <AnchorLinkIcon size={13} />}
                </a>
              </div>

              {sec.paragraphs.map((p, idx) => (
                <p key={idx}>{pick(p)}</p>
              ))}

              {sec.pathCards && <PathCardGrid cards={sec.pathCards} pick={pick} />}

              {sec.steps && <StepList steps={sec.steps} pick={pick} />}

              {sec.tracks && <TrackSwitcher tracks={sec.tracks} pick={pick} english={english} />}

              {sec.diagram === 'edge-cloud-arch' && <EdgeCloudArchDiagram english={english} />}
              {sec.diagram === 'learning-loop' && <LearningLoopDiagram english={english} />}

              {sec.bullets && (
                <ul className="ib-docs-bullets">
                  {sec.bullets.map((b, idx) => (
                    <li key={idx}>{pick(b)}</li>
                  ))}
                </ul>
              )}

              {sec.table && <DocsTable table={sec.table} pick={pick} />}

              {sec.codeBlock && (
                <CopyableCodeBlock
                  block={sec.codeBlock}
                  english={english}
                  testIdPrefix={`ib-doc-code-${sec.id}`}
                />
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

              {sec.callout && <DocsCalloutBox callout={sec.callout} pick={pick} />}

              {sec.faqs && <FaqAccordionList faqs={sec.faqs} pick={pick} english={english} />}
            </section>
          ))}

          {/* Chapter Pagination Footer */}
          <nav
            className="ib-docs-pagination"
            aria-label={text('上下章节切换', 'Chapter pagination')}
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
                {text('进入工作台开始练习 →', 'Enter Workspace →')}
              </Link>
            )}
          </nav>
        </main>

        {/* Right Column: 220px Sticky Scroll-Spy On-This-Page TOC */}
        <aside className="ib-docs-toc" aria-label={text('本页目录', 'On this page')}>
          <div className="ib-docs-toc-title">{text('本页目录', 'On This Page')}</div>
          <ul className="ib-docs-toc-list">
            {activeGuide.sections.map((sec) => {
              const isCurrent = activeSectionId === sec.id;
              return (
                <li key={sec.id}>
                  <a
                    href={`#${sec.id}`}
                    className={`ib-docs-toc-link ${isCurrent ? 'is-active' : ''}`}
                    aria-current={isCurrent ? 'location' : undefined}
                    onClick={() => setActiveSectionId(sec.id)}
                  >
                    {pick(sec.heading)}
                  </a>
                </li>
              );
            })}
          </ul>
        </aside>
      </div>

      {/* 100% Opaque Mobile Slide-Over Grouped Chapter Drawer */}
      {drawerOpen && (
        <div
          className="ib-docs-drawer-scrim"
          data-testid="ib-docs-drawer-scrim"
          onClick={(e) => {
            if (e.target === e.currentTarget) setDrawerOpen(false);
          }}
        >
          <div
            id="ib-docs-mobile-drawer"
            ref={drawerPanelRef}
            className="ib-docs-drawer-panel"
            role="dialog"
            aria-modal="true"
            aria-label={text('文档目录', 'Documentation guides')}
            data-testid="ib-docs-mobile-drawer"
          >
            <div className="ib-docs-drawer-head">
              <span className="ib-docs-drawer-title">
                {text('文档目录（4 组 · 8 篇）', 'Docs Guides (4 groups · 8 pages)')}
              </span>
              <button
                ref={drawerCloseRef}
                type="button"
                className="ib-docs-drawer-close"
                data-testid="ib-docs-drawer-close"
                aria-label={text('关闭目录', 'Close guides menu')}
                onClick={() => setDrawerOpen(false)}
              >
                <CloseIcon size={15} />
              </button>
            </div>
            <div className="ib-docs-drawer-scroll">
              {renderGroupedNavigation('ib-docs-drawer-nav', () => setDrawerOpen(false))}
              <div className="ib-docs-sidebar-foot">
                <Link to="/welcome" className="ib-docs-toc-link" onClick={() => setDrawerOpen(false)}>
                  {text('← 返回产品首页', '← Back to Product Home')}
                </Link>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 100% Opaque Cmd/Ctrl+K Grouped Instant Search Modal */}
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
            aria-label={text('检索产品与工程文档', 'Search documentation')}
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
                  '搜索斜杠命令、语音伴学、CLI、curriculum、MCP、排错…',
                  'Search slash skills, voice, CLI, curriculum, MCP, FAQ…',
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

            <div
              id="doc-search-options"
              className="ib-cmdk-results"
              role="listbox"
              aria-label={text('搜索结果', 'Results')}
              data-testid="ib-docs-cmdk-results"
            >
              {hits.length === 0 ? (
                <div className="ib-cmdk-empty">
                  {text('未匹配到相关文档章节，请尝试其他关键词。', 'No matching guide sections found.')}
                </div>
              ) : (
                groupedHits.map((grp) => (
                  <div key={grp.groupLabel} className="ib-cmdk-group">
                    <div className="ib-cmdk-group-title">{grp.groupLabel}</div>
                    {grp.items.map(({ hit, flatIndex }) => (
                      <button
                        key={`${hit.slug}:${hit.sectionId}`}
                        type="button"
                        role="option"
                        id={`doc-option-${flatIndex}`}
                        tabIndex={-1}
                        aria-selected={flatIndex === selectedHitIdx}
                        data-testid={`ib-docs-cmdk-hit-${flatIndex}`}
                        className={`ib-cmdk-item ${flatIndex === selectedHitIdx ? 'is-selected' : ''}`}
                        onMouseEnter={() => setSelectedHitIdx(flatIndex)}
                        onClick={() => selectSearchHit(flatIndex)}
                      >
                        <span className="ib-cmdk-item-title">
                          {hit.guideTitle} → {hit.sectionHeading}
                        </span>
                        <span className="ib-cmdk-item-sub">{hit.snippet}</span>
                      </button>
                    ))}
                  </div>
                ))
              )}
            </div>

            <div className="ib-cmdk-footer">
              <span>{text('↑↓ 切换结果 · Enter 跳转章节', '↑↓ Navigate · Enter to jump')}</span>
              <span>
                {text(`共 ${hits.length} 条结果 · 即时检索`, `${hits.length} results · Instant`)}
              </span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
