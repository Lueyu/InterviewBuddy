import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocale } from '../../i18n';
import { Keycap } from '../kit/TactileControls';
import { useOnboarding } from './OnboardingContext';

interface TourStepDef {
  id: string;
  selector: string;
  mobileSelector?: string;
  titleZh: string;
  titleEn: string;
  bodyZh: string;
  bodyEn: string;
  preferPlacement: 'top' | 'bottom' | 'right';
}

const TOUR_STEPS: ReadonlyArray<TourStepDef> = [
  {
    id: 'composer',
    selector: '[data-tour-id="composer"]',
    titleZh: '极净对话画布与 / 快捷指令',
    titleEn: 'Serene chat canvas & / slash commands',
    bodyZh: '直接输入问题或贴入代码即可对话。输入 / 随时唤出模拟面试、专项练习、实时出卷与知识卡等全部模式。',
    bodyEn: 'Ask anything or paste code directly. Type / anytime to summon mock interviews, drills, live exams, or study tools.',
    preferPlacement: 'top',
  },
  {
    id: 'composer-pills',
    selector: '[data-tour-id="composer-pills"]',
    titleZh: '按需召唤工业仪器，画布始终极净',
    titleEn: 'On-demand precision instruments',
    bodyZh: '点击左下角 + 或底栏工具胶囊，按需呼出「面试官压力旋钮」「6 题型实时出卷舱」与「通勤播客」，用完即收不占屏。',
    bodyEn: 'Click + or the composer pills to summon the Pressure Knob, 6-format Live Exam builder, and Commute Podcasts on demand.',
    preferPlacement: 'top',
  },
  {
    id: 'cmdk',
    selector: '[data-tour-id="cmdk-trigger"]',
    mobileSelector: '[data-tour-id="mobile-drawer-trigger"]',
    titleZh: '全局快速跳转 ⌘K（移动端抽屉菜单）',
    titleEn: 'Global Command Palette ⌘K',
    bodyZh: '随时按 ⌘K / Ctrl+K 秒搜历史对话、题库题目与待审面经，或一键重播向导与导览；手机端轻点左上角抽屉键即可查看全部入口。',
    bodyEn: 'Press ⌘K / Ctrl+K to jump across chats, questions, review drafts, or replay this tour. On mobile, use the top-left drawer.',
    preferPlacement: 'bottom',
  },
  {
    id: 'sidebar',
    selector: '[data-tour-id="sidebar-nav"]',
    mobileSelector: '[data-tour-id="mobile-nav"]',
    titleZh: '核心功能模块与数字分身',
    titleEn: 'Five workspaces & Digital Twin',
    bodyZh: '在「费曼伴学台」「严肃考核场」「数字分身 & JD」「题库·笔记·播客」与「插件与本地边缘」间流畅切换，侧栏支持一键折叠。',
    bodyEn: 'Switch between Feynman Companion, Assessment Arena, Digital Twin & JD, Library (bank, notes & podcasts), and Plugins & Edge.',
    preferPlacement: 'right',
  },
  {
    id: 'tasks-account',
    selector: '[data-tour-id="topbar-tasks-account"]',
    titleZh: '消息中心与账号安全管理',
    titleEn: 'Task Center & Account Security',
    bodyZh: '后台 AI 组卷与长耗时任务会在这里实时播报进度；在设置 → 账号安全中可绑定 Google / 微信 / GitHub、切换 Demo 或重播导览。',
    bodyEn: 'Track background live-exam & scan tasks here. Link Google/WeChat/GitHub, switch Demo, or replay tours in Settings.',
    preferPlacement: 'bottom',
  },
];

interface RectBox {
  top: number;
  left: number;
  width: number;
  height: number;
}

export default function SpotlightTour() {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const { tourOpen, completeTour, skipTour } = useOnboarding();
  const [index, setIndex] = useState(0);
  const [rect, setRect] = useState<RectBox | null>(null);
  const [measuredPopHeight, setMeasuredPopHeight] = useState(240);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (tourOpen) setIndex(0);
  }, [tourOpen]);

  const current = TOUR_STEPS[index] ?? TOUR_STEPS[0];

  const measure = useCallback(
    (allowScroll = false) => {
      if (!tourOpen || typeof window === 'undefined') return;
      const isMobile = window.innerWidth <= 768;
      const sel = isMobile && current.mobileSelector ? current.mobileSelector : current.selector;
      const el = document.querySelector<HTMLElement>(sel) ?? document.querySelector<HTMLElement>(current.selector);
      if (!el) {
        setRect(null);
        return;
      }
      let box = el.getBoundingClientRect();
      if (allowScroll && typeof el.scrollIntoView === 'function') {
        const bottomBound = isMobile ? window.innerHeight - 250 : window.innerHeight - 20;
        if (box.top < 8 || box.bottom > bottomBound) {
          try {
            el.scrollIntoView({ behavior: 'instant' as ScrollBehavior, block: isMobile ? 'center' : 'nearest' });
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
      const right = Math.min(window.innerWidth - 6, box.right + pad);
      const bottom = Math.min(window.innerHeight - 6, box.bottom + pad);
      setRect({
        top,
        left,
        width: Math.max(0, right - left),
        height: Math.max(0, bottom - top),
      });
      if (popoverRef.current) {
        const ph = popoverRef.current.getBoundingClientRect().height;
        if (ph > 80) setMeasuredPopHeight(Math.ceil(ph));
      }
    },
    [tourOpen, current],
  );

  useLayoutEffect(() => {
    if (!tourOpen) return;
    measure(true);
    const timer = window.setTimeout(() => measure(false), 120);
    const onViewport = () => measure(false);
    window.addEventListener('resize', onViewport);
    window.addEventListener('scroll', onViewport, true);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, true);
    };
  }, [tourOpen, index, measure]);

  const goNext = useCallback(() => {
    if (index + 1 >= TOUR_STEPS.length) {
      void completeTour();
    } else {
      setIndex((i) => i + 1);
    }
  }, [index, completeTour]);

  const goPrev = useCallback(() => {
    setIndex((i) => Math.max(0, i - 1));
  }, []);

  useEffect(() => {
    if (!tourOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        void skipTour();
      } else if (e.key === 'ArrowRight' || e.key === 'Enter') {
        e.preventDefault();
        goNext();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        goPrev();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [tourOpen, goNext, goPrev, skipTour]);

  if (!tourOpen) return null;

  const isMobileViewport = typeof window !== 'undefined' && window.innerWidth <= 768;
  const popWidth = isMobileViewport ? Math.min(window.innerWidth - 24, 366) : 432;
  const popHeight = measuredPopHeight;
  const gap = 20;
  let popTop = Math.max(24, (typeof window !== 'undefined' ? window.innerHeight : 800) / 2 - popHeight / 2);
  let popLeft = Math.max(12, (typeof window !== 'undefined' ? window.innerWidth : 1200) / 2 - popWidth / 2);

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
        className="cp-tour-popover"
        style={isMobileViewport ? undefined : { top: popTop, left: popLeft }}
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
            onClick={() => void skipTour()}
          >
            {text('跳过导览', 'Skip tour')}
          </button>
        </div>

        <h3 id="cp-tour-title">{text(current.titleZh, current.titleEn)}</h3>
        <p>{text(current.bodyZh, current.bodyEn)}</p>

        <div className="cp-tour-pop-foot">
          <div className="cp-tour-keys" aria-hidden="true">
            <Keycap>←</Keycap>
            <Keycap>→</Keycap>
            <Keycap>ESC</Keycap>
          </div>
          <div className="cp-tour-actions">
            {index > 0 && (
              <button type="button" className="cp-tour-btn-ghost" onClick={goPrev}>
                {text('上一步', 'Back')}
              </button>
            )}
            <button type="button" className="cp-tour-btn-primary" onClick={goNext}>
              {index + 1 >= TOUR_STEPS.length
                ? text('完成导览，开始练习 ✓', 'Finish tour ✓')
                : text(`下一步 (${index + 2}/${TOUR_STEPS.length}) →`, `Next (${index + 2}/${TOUR_STEPS.length}) →`)}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
