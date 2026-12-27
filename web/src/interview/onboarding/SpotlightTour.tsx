import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocale } from '../../i18n';
import { useIsMobile } from '../mobile/useMobileViewport';
import { useDialogFocusTrap } from '../kit/useDialogFocusTrap';
import { Keycap } from '../kit/TactileControls';
import { useOnboarding } from './OnboardingContext';
import { usePackCapabilities } from '../packCapabilities';

interface TourStepDef {
  id: string;
  selector: string;
  mobileSelector?: string;
  titleZh: string;
  titleEn: string;
  bodyZh: string;
  bodyEn: string;
  mobileBodyZh?: string;
  mobileBodyEn?: string;
  preferPlacement: 'top' | 'bottom' | 'right';
}

const TOUR_STEPS: ReadonlyArray<TourStepDef> = [
  {
    id: 'composer',
    selector: '[data-tour-id="composer"]',
    titleZh: '提问或开始练习',
    titleEn: 'Ask a question or practice',
    bodyZh: '在输入框里写下问题，或粘贴一段代码。输入 / 可以选择练习方式。',
    bodyEn: 'Ask a question or paste code. Type / for practice options.',
    preferPlacement: 'top',
  },
  {
    id: 'composer-pills',
    selector: '[data-tour-id="composer-pills"]',
    titleZh: '添加材料或切换工具',
    titleEn: 'Use materials and tools',
    bodyZh: '点击输入框旁的加号，选择要带入对话的材料或工具。',
    bodyEn: 'Use the plus button beside the message box to add materials or choose a tool.',
    preferPlacement: 'top',
  },
  {
    id: 'cmdk',
    selector: '[data-tour-id="cmdk-trigger"]',
    mobileSelector: '[data-tour-id="mobile-drawer-trigger"]',
    titleZh: '快速搜索与历史对话',
    titleEn: 'Search & past conversations',
    bodyZh: '按 Ctrl+K 或 ⌘K 快速检索历史对话、题库与功能入口。',
    bodyEn: 'Press Ctrl+K or ⌘K to search past chats, questions, and workspace pages.',
    mobileBodyZh: '打开左上角菜单查看历史对话，或切换最近会话。',
    mobileBodyEn: 'Open the top-left menu to find past chats and switch sessions.',
    preferPlacement: 'bottom',
  },
  {
    id: 'sidebar',
    selector: '[data-tour-id="sidebar-nav"]',
    mobileSelector: '[data-tour-id="mobile-nav"]',
    titleZh: '测评、档案和资料',
    titleEn: 'Assessments, profile and library',
    bodyZh: '用导航栏开始测评、查看备战档案，或回到资料库里的题目和笔记。',
    bodyEn: 'Use the navigation bar to start an assessment, open your profile, or find questions and notes in the library.',
    preferPlacement: 'right',
  },
  {
    id: 'tasks-account',
    selector: '[data-testid="cp-account-profile-trigger"]',
    mobileSelector: '[data-testid="mobile-topbar-more-trigger"]',
    titleZh: '设置、设备与账号',
    titleEn: 'Settings, devices & account',
    bodyZh: '在左下角账号卡片或右上菜单中管理模型、本地设备与账号设置。',
    bodyEn: 'Open your account card or top menu to configure models, local devices, and account settings.',
    preferPlacement: 'top',
  },
];

interface RectBox {
  top: number;
  left: number;
  width: number;
  height: number;
}

export default function SpotlightTour() {
  const isMobileViewport = useIsMobile();
  const english = useLocale() === 'en';
  const caps = usePackCapabilities();
  const text = (zh: string, en: string) => (english ? en : zh);
  const { tourOpen, completeTour, skipTour, closeTourForVisit } = useOnboarding();
  const [index, setIndex] = useState(0);
  const pending = useRef(false);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [rect, setRect] = useState<RectBox | null>(null);
  const [measuredPopHeight, setMeasuredPopHeight] = useState(240);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (tourOpen) {
      setIndex(0);
      setSaveFailed(false);
    }
  }, [tourOpen]);

  const current = TOUR_STEPS[index] ?? TOUR_STEPS[0];

  const measure = useCallback(
    (allowScroll = false) => {
      if (!tourOpen || typeof window === 'undefined') return;
      const sel = isMobileViewport && current.mobileSelector ? current.mobileSelector : current.selector;
      const el = document.querySelector<HTMLElement>(sel) ?? document.querySelector<HTMLElement>(current.selector);
      if (!el) {
        setRect(null);
        return;
      }
      const vh = window.visualViewport?.height ?? window.innerHeight;
      const vw = window.visualViewport?.width ?? window.innerWidth;
      let box = el.getBoundingClientRect();
      if (allowScroll && typeof el.scrollIntoView === 'function') {
        const bottomBound = vh - 8;
        if (box.top < 8 || box.bottom > bottomBound) {
          try {
            el.scrollIntoView({ behavior: 'instant' as ScrollBehavior, block: isMobileViewport ? 'center' : 'nearest' });
          } catch {
            el.scrollIntoView();
          }
          box = el.getBoundingClientRect();
        }
      }
      if (box.width <= 0 || box.height <= 0) {
        setRect(null);
        return;
      }
      const pad = 8;
      const top = Math.max(6, box.top - pad);
      const left = Math.max(6, box.left - pad);
      const right = Math.min(vw - 6, box.right + pad);
      const bottom = Math.min(vh - 6, box.bottom + pad);
      const nextRect: RectBox = {
        top,
        left,
        width: Math.max(0, right - left),
        height: Math.max(0, bottom - top),
      };
      setRect((prev) =>
        prev
        && Math.abs(prev.top - nextRect.top) < 1
        && Math.abs(prev.left - nextRect.left) < 1
        && Math.abs(prev.width - nextRect.width) < 1
        && Math.abs(prev.height - nextRect.height) < 1
          ? prev
          : nextRect,
      );
      if (popoverRef.current) {
        const ph = popoverRef.current.getBoundingClientRect().height;
        if (ph > 80) {
          const nextPh = Math.ceil(ph);
          setMeasuredPopHeight((prev) => (prev === nextPh ? prev : nextPh));
        }
      }
    },
    [tourOpen, current, isMobileViewport],
  );

  useLayoutEffect(() => {
    if (!tourOpen) return;
    measure(true);
    let rafId = 0;
    const scheduleMeasure = () => {
      if (rafId) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = 0;
        measure(false);
      });
    };
    const timer = window.setTimeout(() => measure(false), 120);
    const settleTimer = window.setTimeout(() => measure(false), 360);
    const onViewport = () => measure(false);
    window.addEventListener('resize', onViewport);
    window.addEventListener('scroll', onViewport, true);
    const vv = window.visualViewport;
    vv?.addEventListener('resize', onViewport);
    vv?.addEventListener('scroll', onViewport);
    const sel = isMobileViewport && current.mobileSelector ? current.mobileSelector : current.selector;
    const targetEl = document.querySelector<HTMLElement>(sel) ?? document.querySelector<HTMLElement>(current.selector);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(scheduleMeasure);
      if (targetEl) ro.observe(targetEl);
      if (targetEl?.parentElement) ro.observe(targetEl.parentElement);
      ro.observe(document.body);
    }
    let mo: MutationObserver | null = null;
    if (typeof MutationObserver !== 'undefined') {
      const root = document.querySelector('main') ?? document.body;
      mo = new MutationObserver(scheduleMeasure);
      mo.observe(root, { attributes: true, childList: true, subtree: true });
    }
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      window.clearTimeout(timer);
      window.clearTimeout(settleTimer);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, true);
      vv?.removeEventListener('resize', onViewport);
      vv?.removeEventListener('scroll', onViewport);
      ro?.disconnect();
      mo?.disconnect();
    };
  }, [tourOpen, index, measure, current, isMobileViewport]);

  const finish = useCallback(async (save: () => Promise<void>) => {
    if (pending.current) return;
    pending.current = true;
    setSaving(true);
    setSaveFailed(false);
    try {
      await save();
    } catch {
      setSaveFailed(true);
    } finally {
      pending.current = false;
      setSaving(false);
    }
  }, []);

  useDialogFocusTrap({
    open: tourOpen,
    containerRef: popoverRef,
    onClose: () => saveFailed ? closeTourForVisit() : void finish(skipTour),
  });

  const goNext = useCallback(() => {
    if (pending.current) return;
    if (index + 1 >= TOUR_STEPS.length) {
      void finish(completeTour);
    } else {
      setIndex((i) => i + 1);
    }
  }, [index, completeTour, finish]);

  const goPrev = useCallback(() => {
    if (!pending.current) setIndex((i) => Math.max(0, i - 1));
  }, []);

  useEffect(() => {
    if (!tourOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || pending.current) return;
      if (e.key === 'ArrowRight' || (e.key === 'Enter' && e.target === popoverRef.current)) {
        e.preventDefault();
        goNext();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        goPrev();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [tourOpen, goNext, goPrev]);

  if (!tourOpen) return null;

  const liveVh = typeof window !== 'undefined' ? (window.visualViewport?.height ?? window.innerHeight) : 800;
  const liveVw = typeof window !== 'undefined' ? (window.visualViewport?.width ?? window.innerWidth) : 1200;
  const dockTop = isMobileViewport && rect && rect.top + rect.height / 2 > liveVh / 2;
  const popWidth = isMobileViewport ? Math.min(liveVw - 24, 366) : 432;
  const popHeight = measuredPopHeight;
  const gap = 20;
  let popTop = Math.max(24, liveVh / 2 - popHeight / 2);
  let popLeft = Math.max(12, liveVw / 2 - popWidth / 2);

  if (rect && typeof window !== 'undefined' && !isMobileViewport) {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (current.preferPlacement === 'top' && rect.top > popHeight + gap + 8) {
      popTop = rect.top - popHeight - gap;
      popLeft = Math.min(Math.max(16, rect.left), vw - popWidth - 16);
    } else if (current.preferPlacement === 'right' && rect.left + rect.width + popWidth + gap + 8 < vw) {
      popTop = Math.min(Math.max(16, rect.top), vh - popHeight - 16);
      popLeft = rect.left + rect.width + gap;
    } else if (rect.top + rect.height + popHeight + gap + 8 < vh) {
      popTop = rect.top + rect.height + gap;
      popLeft = Math.min(Math.max(16, rect.left + rect.width - popWidth), vw - popWidth - 16);
    } else {
      popTop = Math.max(20, rect.top - popHeight - gap);
      popLeft = Math.min(Math.max(16, rect.left), vw - popWidth - 16);
    }
  }

  return (
    <div
      className="cp-tour-layer"
      role="dialog"
      aria-modal="true"
      aria-busy={saving}
      aria-labelledby="cp-tour-title"
      data-testid="cp-spotlight-tour"
    >
      {rect ? (
        <div
          className="cp-tour-spotlight-ring"
          style={{ top: rect.top, left: rect.left, width: rect.width, height: rect.height }}
          aria-hidden="true"
        />
      ) : (
        <div className="cp-tour-backdrop-only" aria-hidden="true" />
      )}

      <div
        ref={popoverRef}
        tabIndex={-1}
        className="cp-tour-popover"
        data-dock={dockTop ? 'top' : 'bottom'}
        style={isMobileViewport
          ? rect ? { maxHeight: Math.max(100, (dockTop ? rect.top : window.innerHeight - rect.top - rect.height) - 6) } : undefined
          : { top: popTop, left: popLeft }}
      >
        <div className="cp-tour-pop-head">
          <div className="cp-tour-step-group">
            <span className="cp-tour-badge">
              {text(`导览 ${index + 1} / ${TOUR_STEPS.length}`, `Tour ${index + 1} / ${TOUR_STEPS.length}`)}
            </span>
            <span className="cp-tour-dots" aria-hidden="true">
              {TOUR_STEPS.map((st, idx) => (
                <span
                  key={st.id}
                  className={`cp-tour-dot${idx === index ? ' is-active' : idx < index ? ' is-done' : ''}`}
                />
              ))}
            </span>
          </div>
          <button
            type="button"
            className="cp-auth-link-btn"
            style={{ color: 'var(--cp-text-muted)' }}
            disabled={saving}
            onClick={() => void finish(skipTour)}
          >
            {text('跳过导览', 'Skip tour')}
          </button>
        </div>

        <h3 id="cp-tour-title">{text(current.titleZh, current.titleEn)}</h3>
        <p>
          {current.id === 'composer' && caps.isConsulting
            ? text(
                '在输入框里写下商业案例题目或粘贴简历/背景材料。输入 / 可以选择练习方式。',
                'Write a business case prompt or paste your resume/background notes. Type / for practice options.',
              )
            : isMobileViewport && current.mobileBodyZh && current.mobileBodyEn
              ? text(current.mobileBodyZh, current.mobileBodyEn)
              : text(current.bodyZh, current.bodyEn)}
        </p>

        {saving && <span role="status">{text('正在保存导览进度…', 'Saving tour progress…')}</span>}
        {saveFailed && (
          <div role="alert">
            {text('导览进度未保存，请重试。', 'Tour progress was not saved. Try again.')}
            <button type="button" className="cp-tour-btn-ghost" onClick={closeTourForVisit}>
              {text('仅本次关闭', 'Close for this visit')}
            </button>
          </div>
        )}
        <div className="cp-tour-pop-foot">
          <div className="cp-tour-keys" aria-hidden="true">
            <Keycap>←</Keycap>
            <Keycap>→</Keycap>
            <Keycap>ESC</Keycap>
          </div>
          <div className="cp-tour-actions">
            {index > 0 && (
              <button type="button" className="cp-tour-btn-ghost" disabled={saving} onClick={goPrev}>
                {text('上一步', 'Back')}
              </button>
            )}
            <button type="button" className="cp-tour-btn-primary" disabled={saving} onClick={goNext}>
              {index + 1 >= TOUR_STEPS.length
                ? text('完成导览 ✓', 'Finish tour ✓')
                : text(`下一步 (${index + 2}/${TOUR_STEPS.length}) →`, `Next (${index + 2}/${TOUR_STEPS.length}) →`)}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
