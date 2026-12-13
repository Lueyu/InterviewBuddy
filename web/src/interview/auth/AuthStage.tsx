import type { ReactNode } from 'react';
import { useInRouterContext, useNavigate } from 'react-router-dom';
import { switchLocalWorkspace } from '../../api/localTransport';
import { setLocale, useLocale } from '../../i18n';
import {
  CarvedCinnabarSeal,
  EditorialBrandMark,
  MoonIcon,
  SunIcon,
} from '../../public/EditorialArtwork';
import { OsCommandTerminal } from '../../public/PublicChrome';
import { setEditorialTheme } from '../../public/editorialTheme';
import '../../public/public.css';
import { useInterviewAppearance } from '../appearance';
import { EvidenceGauge, type GaugeDomain } from '../kit/EvidenceGauge';
import { Icon } from '../kit/Icon';
import { useSpotlightHover } from '../kit/tactileFeedback';

const PREVIEW_DOMAINS: ReadonlyArray<GaugeDomain> = [
  { key: 'core', name: '岗位专业力', current: 4.1, target: 4.0, status: 'PASS' },
  { key: 'case', name: '案例拆解', current: 4.0, target: 4.0, status: 'PASS' },
  { key: 'data', name: '数据推演', current: 3.1, target: 4.0, status: 'PARTIAL' },
  { key: 'exec', name: '方案落地', current: 2.3, target: 4.0, status: 'GAP' },
  { key: 'risk', name: '风险权衡', current: null, target: 4.0, status: 'UNKNOWN' },
  { key: 'comm', name: '结构化表达', current: null, target: 4.0, status: 'UNKNOWN' },
];

function RouterJump({
  to,
  className,
  testId,
  onBeforeNavigate,
  children,
}: {
  to: string;
  className?: string;
  testId?: string;
  onBeforeNavigate?: () => void;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  return (
    <a
      href={to}
      data-testid={testId}
      className={className}
      onClick={(e) => {
        e.preventDefault();
        onBeforeNavigate?.();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}

function SafeAuthLink({
  to,
  className,
  testId,
  onBeforeNavigate,
  children,
}: {
  to: string;
  className?: string;
  testId?: string;
  onBeforeNavigate?: () => void;
  children: ReactNode;
}) {
  const inRouter = useInRouterContext();
  if (inRouter) {
    return (
      <RouterJump to={to} className={className} testId={testId} onBeforeNavigate={onBeforeNavigate}>
        {children}
      </RouterJump>
    );
  }
  return (
    <a
      href={to}
      data-testid={testId}
      className={className}
      onClick={() => {
        onBeforeNavigate?.();
      }}
    >
      {children}
    </a>
  );
}

export default function AuthStage({ children }: { children: ReactNode }) {
  const locale = useLocale();
  const english = locale === 'en';
  const { dark, setPreference } = useInterviewAppearance();
  const spotlight = useSpotlightHover();
  const text = (zh: string, en: string) => (english ? en : zh);

  const switchToDay = () => {
    setPreference('light');
    setEditorialTheme('day');
  };

  const switchToNight = () => {
    setPreference('dark');
    setEditorialTheme('night');
  };

  return (
    <div
      className="cp-auth-root ib-ed-root"
      data-ib-theme={dark ? 'night' : 'day'}
      data-testid="cp-auth-stage"
    >
      <div className="ib-ed-grain" aria-hidden="true" />
      <div className="cp-auth-blueprint-arc" aria-hidden="true" />

      <div className="cp-auth-split">
        {/* Left 56% Editorial Paper & Ink Product + Edge Pairing Stage (Figma 06B) */}
        <section className="cp-auth-stage" aria-label={text('InterviewBuddy 产品介绍', 'InterviewBuddy overview')}>
          <div className="cp-auth-brand-row">
            <div className="cp-auth-brand-identity">
              <EditorialBrandMark size={30} />
              <div className="cp-auth-brand-titles">
                <span className="cp-auth-brand-name">InterviewBuddy</span>
              </div>
            </div>

            <nav className="cp-auth-nav-strip" aria-label={text('登录页快捷导航', 'Auth quick links')}>
              <SafeAuthLink
                to="/welcome"
                testId="cp-auth-back-home"
                className="cp-auth-nav-link"
              >
                {text('← 返回产品首页', '← Product Home')}
              </SafeAuthLink>
              <SafeAuthLink
                to="/docs"
                testId="cp-auth-open-docs"
                className="cp-auth-nav-link"
              >
                {text('阅读文档 /docs', 'Read Docs /docs')}
              </SafeAuthLink>
              <SafeAuthLink
                to="/chat?demo=1"
                testId="cp-auth-enter-demo"
                className="cp-auth-nav-link"
                onBeforeNavigate={() => {
                  try {
                    switchLocalWorkspace('demo');
                  } catch {
                    /* ignore storage errors */
                  }
                }}
              >
                {text('免登录体验只读 Demo', 'Read-Only Demo')}
              </SafeAuthLink>
            </nav>
          </div>

          <div className="cp-auth-hero-stack">
            <div className="cp-auth-hero-copy cp-auth-hero-copy-row">
              <div>
                <h1>
                  {text('真正懂你背景的', 'A personal interviewer')}
                  <br />
                  {text('个性化面试官。', 'who knows your background.')}
                </h1>
                <p className="cp-auth-hero-tagline">
                  {text(
                    '通勤语音费曼伴学 · 本地电脑源码核对 · 隔天变体防伪复测',
                    'Anywhere voice study · Local computer code proof · Spaced blind retests',
                  )}
                </p>
              </div>
              <CarvedCinnabarSeal english={english} size={50} />
            </div>

            <div className="cp-auth-instrument-card cp-spotlight-card" {...spotlight}>
              <div className="cp-auth-instrument-head">
                <span className="cp-auth-live-title">
                  <span className="cp-auth-live-dot" aria-hidden="true" />
                  {text('真实证据闭环 · 伴学不虚增能力分', 'Honest Evidence Loop · Study Never Inflates Mastery')}
                </span>
              </div>

              <div className="cp-auth-instrument-body">
                <div className="cp-auth-gauge-well">
                  <EvidenceGauge
                    domains={PREVIEW_DOMAINS}
                    size={126}
                    subtitle={text('有独立证据', 'evidenced')}
                    unknownLabel={text('示例 · 2 项待评估', 'Example · 2 unassessed')}
                    showLegend
                    legendLabels={{
                      pass: text('达标', 'Pass'),
                      partial: text('部分', 'Partial'),
                      gap: text('待补', 'Gap'),
                      unknown: text('未知', 'Unknown'),
                    }}
                  />
                  <span className="cp-auth-gauge-caption">
                    {text('6 能力域实证进度', '6-domain evidence progress')}
                  </span>
                </div>

                <div className="cp-auth-loop-list">
                  <div className="cp-auth-loop-row">
                    <span className="cp-auth-loop-num">01</span>
                    <div className="cp-auth-loop-copy">
                      <strong>{text('真实作答诊断', 'Real-Answer Diagnosis')}</strong>
                      <span>
                        {text('语音用于练习，独立作答后再评估', 'Practise by voice, then answer independently for assessment')}
                      </span>
                    </div>
                    <span className="cp-auth-loop-tag is-score">{text('独立评分', 'Scored')}</span>
                  </div>
                  <div className="cp-auth-loop-row">
                    <span className="cp-auth-loop-num">02</span>
                    <div className="cp-auth-loop-copy">
                      <strong>{text('按失分项精学', 'Targeted Gap Study')}</strong>
                      <span>
                        {text('费曼口述 × 本地电脑源码核对 · 本人代码微教学', 'Feynman voice × local computer code audit · Micro-lesson')}
                      </span>
                    </div>
                    <span className="cp-auth-loop-tag is-partial">{text('靶向补齐', 'Focused')}</span>
                  </div>
                  <div className="cp-auth-loop-row">
                    <span className="cp-auth-loop-num">03</span>
                    <div className="cp-auth-loop-copy">
                      <strong>{text('同域新题复测', 'Fresh Domain Retest')}</strong>
                      <span>
                        {text('1/3/7 天碎片语音变体复测 · 刷新真实能力坐标', '1/3/7d spoken variant retests · Refresh verified mastery')}
                      </span>
                    </div>
                    <span className="cp-auth-loop-tag is-pass">{text('实证闭环', 'Verified')}</span>
                  </div>
                </div>
              </div>
            </div>

            {/* Figma 06B Desktop Edge Pairing Preview Card */}
            <div className="cp-auth-edge-pairing-card" data-testid="cp-auth-edge-pairing">
              <div className="cp-auth-edge-pairing-head">
                <span className="cp-auth-edge-pairing-title">
                  {text(
                    '安装电脑端，登录后获取配对码',
                    'Install the CLI, then sign in for a pairing code',
                  )}
                </span>
                <span className="cp-auth-edge-seal-pill">
                  {text('配对后另行授权', 'Separate permission required')}
                </span>
              </div>

              <OsCommandTerminal
                testIdPrefix="cp-auth-os-cmd"
                powershell={`irm {ORIGIN}/install.ps1 | iex`}
                posix={`curl -fsSL {ORIGIN}/install.sh | sh`}
              />
            </div>
          </div>
        </section>

        {/* Right 44% Opaque Xuan-Paper / Pine-Soot Auth Panel */}
        <main className="cp-auth-panel">
          <div className="cp-auth-topbar">
            <div className="cp-auth-mobile-brand">
              <EditorialBrandMark size={25} />
              <span>InterviewBuddy</span>
            </div>

            <div className="cp-auth-util-group">
              <button
                type="button"
                className="cp-auth-util-btn"
                onClick={() => setLocale(english ? 'zh-CN' : 'en')}
                aria-label={text('切换界面语言', 'Switch display language')}
              >
                <Icon name="globe" size={14} />
                <span>{english ? '简体中文' : 'English'}</span>
              </button>

              <div
                className="cp-auth-theme-pill"
                role="group"
                aria-label={text('主题模式', 'Theme mode')}
                data-active-index={dark ? '1' : '0'}
              >
                <span className="cp-auth-theme-thumb" aria-hidden="true" />
                <button
                  type="button"
                  className={!dark ? 'is-active' : ''}
                  aria-pressed={!dark}
                  aria-label={text('宣纸日间主题', 'Warm Xuan-Paper Day theme')}
                  onClick={switchToDay}
                >
                  <SunIcon size={13} />
                  <span>{text('宣纸', 'Paper')}</span>
                </button>
                <button
                  type="button"
                  className={dark ? 'is-active' : ''}
                  aria-pressed={dark}
                  aria-label={text('松烟夜间主题', 'Pine-Soot Night theme')}
                  onClick={switchToNight}
                >
                  <MoonIcon size={13} />
                  <span>{text('松烟', 'Soot')}</span>
                </button>
              </div>
            </div>
          </div>

          <p className="cp-auth-mobile-tagline">
            {text(
              '真正懂你背景的个性化面试官 · 本地电脑源码核对 · 隔天变体复测',
              'Your personal interviewer · Local computer code proof · Spaced retests',
            )}
          </p>

          <div className="cp-auth-mobile-quicklinks">
            <SafeAuthLink to="/welcome" className="cp-auth-nav-link">
              {text('← 产品首页', '← Home')}
            </SafeAuthLink>
            <SafeAuthLink to="/docs" className="cp-auth-nav-link">
              {text('文档 /docs', 'Docs /docs')}
            </SafeAuthLink>
            <SafeAuthLink
              to="/chat?demo=1"
              className="cp-auth-nav-link"
              onBeforeNavigate={() => {
                try {
                  switchLocalWorkspace('demo');
                } catch {
                  /* ignore storage errors */
                }
              }}
            >
              {text('只读 Demo', 'Live Demo')}
            </SafeAuthLink>
          </div>

          {children}
        </main>
      </div>

      <footer className="cp-auth-icp-footer">
        <a
          className="cp-auth-icp-link"
          href="https://beian.miit.gov.cn/"
          target="_blank"
          rel="noopener noreferrer"
        >
          沪ICP备2026066742号-1
        </a>
      </footer>
    </div>
  );
}
