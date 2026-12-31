import React, { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { setLocale, useLocale } from '../i18n';
import {
  CheckIcon,
  CopyIcon,
  EditorialBrandMark,
  MenuIcon,
  MoonIcon,
  SearchIcon,
  SunIcon,
} from './EditorialArtwork';
import {
  applyEditorialThemeToDom,
  hasStoredAuthSession,
  resolveServerOrigin,
  useEditorialTheme,
  usePersistedOsTab,
} from './editorialTheme';

export function enterFeynmanWorkspace(navigate: (to: string) => void): void {
  if (hasStoredAuthSession()) {
    navigate('/chat');
  } else {
    navigate('/login');
  }
}

export function OsCommandTerminal({
  powershell,
  posix,
  npx,
  uvx,
  title,
  testIdPrefix = 'ib-os-cmd',
}: {
  powershell: string;
  posix: string;
  npx?: string;
  uvx?: string;
  title?: string;
  testIdPrefix?: string;
}) {
  const english = useLocale() === 'en';
  const [osTab, setOsTab] = usePersistedOsTab();
  const [registryTab, setRegistryTab] = useState<'npx' | 'uvx' | null>(
    npx ? 'npx' : uvx ? 'uvx' : null,
  );
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const [lastCopiedText, setLastCopiedText] = useState('');

  useEffect(() => {
    if (registryTab === 'npx' && !npx) setRegistryTab(uvx ? 'uvx' : null);
    if (registryTab === 'uvx' && !uvx) setRegistryTab(npx ? 'npx' : null);
  }, [npx, uvx, registryTab]);

  const origin = resolveServerOrigin();
  const resolvedPs = powershell.replace(/\{ORIGIN\}/g, origin);
  const resolvedPosix = posix.replace(/\{ORIGIN\}/g, origin);
  const resolvedNpx = npx ? npx.replace(/\{ORIGIN\}/g, origin) : '';
  const resolvedUvx = uvx ? uvx.replace(/\{ORIGIN\}/g, origin) : '';
  const activeTabKey = registryTab ?? osTab;
  const activeCommand =
    registryTab === 'npx' && resolvedNpx
      ? resolvedNpx
      : registryTab === 'uvx' && resolvedUvx
        ? resolvedUvx
        : osTab === 'powershell'
          ? resolvedPs
          : resolvedPosix;

  const handleCopy = async () => {
    setCopyFailed(false);
    setCopied(false);
    try {
      const clipboard = globalThis.navigator?.clipboard;
      if (!clipboard?.writeText) throw new Error('Clipboard unavailable');
      await clipboard.writeText(activeCommand);
      setLastCopiedText(activeCommand);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopyFailed(true);
    }
  };

  return (
    <div
      className="ib-os-terminal"
      data-testid={testIdPrefix}
      data-active-os={activeTabKey}
      data-copied-text={lastCopiedText}
    >
      <div className="ib-os-terminal-bar">
        <div className="ib-os-tabs" role="tablist" aria-label={title || (english ? 'OS shell syntax' : '操作系统终端语法')}>
          {resolvedNpx ? (
            <button
              type="button"
              role="tab"
              aria-selected={registryTab === 'npx'}
              data-testid={`${testIdPrefix}-tab-npx`}
              className={`ib-os-tab-btn ${registryTab === 'npx' ? 'is-active' : ''}`}
              onClick={() => {
                setRegistryTab('npx');
                setCopied(false);
              }}
            >
              npx<span className="ib-os-tab-extra"> (Node)</span>
            </button>
          ) : null}
          {resolvedUvx ? (
            <button
              type="button"
              role="tab"
              aria-selected={registryTab === 'uvx'}
              data-testid={`${testIdPrefix}-tab-uvx`}
              className={`ib-os-tab-btn ${registryTab === 'uvx' ? 'is-active' : ''}`}
              onClick={() => {
                setRegistryTab('uvx');
                setCopied(false);
              }}
            >
              uv<span className="ib-os-tab-extra"> (Python)</span>
            </button>
          ) : null}
          <button
            type="button"
            role="tab"
            aria-selected={registryTab === null && osTab === 'powershell'}
            data-testid={`${testIdPrefix}-tab-powershell`}
            className={`ib-os-tab-btn ${registryTab === null && osTab === 'powershell' ? 'is-active' : ''}`}
            onClick={() => {
              setRegistryTab(null);
              setOsTab('powershell');
              setCopied(false);
            }}
          >
          PowerShell<span className="ib-os-tab-extra"> 5.1</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={registryTab === null && osTab === 'posix'}
            data-testid={`${testIdPrefix}-tab-posix`}
            className={`ib-os-tab-btn ${registryTab === null && osTab === 'posix' ? 'is-active' : ''}`}
            onClick={() => {
              setRegistryTab(null);
              setOsTab('posix');
              setCopied(false);
            }}
          >
          macOS / Linux
          </button>
        </div>

        <button
          type="button"
          className="ib-os-copy-btn"
          data-testid={`${testIdPrefix}-copy`}
          aria-label={
            copied && lastCopiedText === activeCommand
              ? (english ? 'Copied command' : '已复制命令')
              : (english ? 'Copy command' : '复制命令')
          }
          onClick={() => void handleCopy()}
        >
          {copied ? <CheckIcon size={12} /> : <CopyIcon size={12} />}
          <span aria-live="polite">{copyFailed
            ? (english ? 'Copy manually' : '请手动复制')
            : copied && lastCopiedText === activeCommand ? (english ? 'Copied' : '已复制') : english ? 'Copy' : '复制'}</span>
        </button>
      </div>
      <pre className="ib-os-terminal-pre" data-testid={`${testIdPrefix}-code`}>
        <code>{activeCommand}</code>
      </pre>
    </div>
  );
}

export function PublicNavbar({
  activeSection = 'landing',
  onOpenDocSearch,
}: {
  activeSection?: 'landing' | 'docs';
  onOpenDocSearch?: () => void;
}) {
  const locale = useLocale();
  const english = locale === 'en';
  const [theme, setTheme] = useEditorialTheme();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [scrollHidden, setScrollHidden] = useState(false);
  const headerRef = useRef<HTMLElement>(null);
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    applyEditorialThemeToDom(theme);
  }, [theme]);

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.hash]);

  useEffect(() => {
    if (!mobileOpen) return;
    const onPointerDown = (ev: PointerEvent) => {
      if (headerRef.current && !headerRef.current.contains(ev.target as Node)) {
        setMobileOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setMobileOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [mobileOpen]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    let lastY = window.scrollY || 0;
    const onScroll = () => {
      const y = window.scrollY || 0;
      const delta = y - lastY;
      if (y < 72) {
        setScrollHidden(false);
      } else if (delta > 14 && !mobileOpen) {
        setScrollHidden(true);
      } else if (delta < -14) {
        setScrollHidden(false);
      }
      lastY = y;
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, [mobileOpen]);

  const text = (zh: string, en: string) => (english ? en : zh);
  const isLanding = location.pathname === '/' || location.pathname === '/welcome';
  const anchorHref = (hash: string) => (isLanding ? hash : `/welcome${hash}`);
  const homePath = hasStoredAuthSession() ? '/welcome' : '/';

  return (
    <header
      ref={headerRef}
      className="ib-ed-navbar"
      data-testid="ib-public-navbar"
      data-section={activeSection}
      data-scroll-hidden={scrollHidden ? 'true' : undefined}
    >
      <div className="ib-ed-navbar-inner">
        <Link to={homePath} className="ib-ed-brand-link ib-pub-brand">
          <EditorialBrandMark size={26} />
          <span className="ib-ed-brand-title">
            InterviewBuddy{activeSection === 'docs' && <span className="ib-ed-brand-section">{text(' 文档', ' Docs')}</span>}
          </span>
        </Link>

        <nav className="ib-ed-nav-links" aria-label={text('产品主导航', 'Primary navigation')}>
          <a href={anchorHref('#bento')} className="ib-ed-nav-link">
            {text('功能', 'Features')}
          </a>
          <a
            href="https://agent-interview.icu/"
            target="_blank"
            rel="noopener noreferrer"
            className="ib-ed-nav-link"
          >
            {text('题库', 'Questions')}
          </a>
          <Link
            to="/docs"
            className={`ib-ed-nav-link ${activeSection === 'docs' ? 'is-active' : ''}`}
          >
            {text('文档', 'Docs')}
          </Link>
        </nav>

        <div className="ib-ed-nav-actions">
          {onOpenDocSearch && (
            <button
              type="button"
              className="ib-ed-locale-btn ib-ed-nav-search-btn"
              data-testid="ib-docs-search-trigger"
              onClick={onOpenDocSearch}
              aria-label={text('搜索文档 (Ctrl+K)', 'Search docs (Ctrl+K)')}
            >
              <SearchIcon size={13} />
              <span className="ib-ed-hide-mobile">Ctrl+K</span>
            </button>
          )}

          <div
            className="ib-ed-util-capsule"
            role="group"
            aria-label={text('主题与语言切换', 'Theme and language switch')}
          >
            <button
              type="button"
              data-testid="ib-theme-day"
              aria-pressed={theme === 'day'}
              className={`ib-ed-theme-btn ${theme === 'day' ? 'is-active' : ''}`}
              onClick={() => setTheme('day')}
              aria-label={text('宣纸日间主题', 'Paper Day theme')}
            >
              <SunIcon size={12} />
              <span>{text('宣纸', 'Paper')}</span>
            </button>
            <button
              type="button"
              data-testid="ib-theme-night"
              aria-pressed={theme === 'night'}
              className={`ib-ed-theme-btn ${theme === 'night' ? 'is-active' : ''}`}
              onClick={() => setTheme('night')}
              aria-label={text('松烟夜间主题', 'Soot Night theme')}
            >
              <MoonIcon size={12} />
              <span>{text('松烟', 'Soot')}</span>
            </button>
            <span className="ib-ed-util-sep" aria-hidden="true" />
            <button
              type="button"
              data-testid="ib-locale-toggle"
              className="ib-ed-util-lang-btn"
              onClick={() => setLocale(english ? 'zh-CN' : 'en')}
              aria-label={text('切换至英文 English', 'Switch to Simplified Chinese 简体中文')}
            >
              {english ? '中' : 'EN'}
            </button>
          </div>

          {activeSection === 'docs' ? (
            <Link
              to={homePath}
              data-testid="ib-nav-workspace-btn"
              className="ib-ed-btn-primary ib-ed-btn-pill ib-ed-nav-workspace-inline"
            >
              {text('回到官网', 'Product Home')}
            </Link>
          ) : (
            <button
              type="button"
              data-testid="ib-nav-workspace-btn"
              className="ib-ed-btn-primary ib-ed-btn-pill ib-ed-nav-workspace-inline"
              onClick={() => enterFeynmanWorkspace(navigate)}
            >
              {text('进入工作台', 'Workspace')}
            </button>
          )}

          <button
            type="button"
            className="ib-ed-mobile-menu-btn"
            data-testid="ib-mobile-menu-btn"
            aria-label={mobileOpen ? text('收起导航菜单', 'Close navigation menu') : text('展开导航菜单', 'Open navigation menu')}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((v) => !v)}
          >
            <MenuIcon size={16} />
          </button>
        </div>
      </div>

      {mobileOpen && (
        <div
          className="ib-ed-mobile-drawer-backdrop"
          aria-hidden="true"
          onClick={() => setMobileOpen(false)}
        />
      )}
      <div className={`ib-ed-mobile-drawer ${mobileOpen ? 'is-open' : ''}`}>
        <div className="ib-ed-mobile-drawer-links">
          {activeSection === 'docs' && (
            <Link to={homePath} className="ib-ed-nav-link" onClick={() => setMobileOpen(false)}>
              {text('回到官网', 'Product Home')}
            </Link>
          )}
          <a href={anchorHref('#bento')} className="ib-ed-nav-link" onClick={() => setMobileOpen(false)}>
            {text('功能', 'Features')}
          </a>
          <a
            href="https://agent-interview.icu/"
            target="_blank"
            rel="noopener noreferrer"
            className="ib-ed-nav-link"
            onClick={() => setMobileOpen(false)}
          >
            {text('题库 ↗', 'Questions ↗')}
          </a>
          <Link to="/docs" className="ib-ed-nav-link" onClick={() => setMobileOpen(false)}>
            {text('文档', 'Docs')}
          </Link>
        </div>
        <div className="ib-ed-mobile-drawer-actions">
          <button
            type="button"
            data-testid="ib-mobile-drawer-workspace-btn"
            className="ib-ed-btn-primary ib-ed-btn-pill"
            onClick={() => enterFeynmanWorkspace(navigate)}
          >
            {text('进入工作台', 'Workbench')}
          </button>
          <button
            type="button"
            data-testid="ib-mobile-drawer-locale-btn"
            className="ib-ed-locale-btn"
            onClick={() => setLocale(english ? 'zh-CN' : 'en')}
          >
            {english ? '切换：简体中文' : 'Language: English'}
          </button>
        </div>
      </div>
    </header>
  );
}
