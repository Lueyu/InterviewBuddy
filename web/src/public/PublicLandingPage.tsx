import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useLocale } from '../i18n';
import {
  HeroCalibrationArtwork,
  ManuscriptCornerMarks,
  RedPenUnderline,
} from './EditorialArtwork';
import {
  enterFeynmanWorkspace,
  PublicNavbar,
} from './PublicChrome';
import { useEditorialTheme } from './editorialTheme';
import './public.css';

type PrivacyTier = 'ask' | 'workspace' | 'global';
type ProbeTarget = 'ssh' | 'env' | 'repo';
type RetentionNodeKey = 'feynman' | 'day1' | 'day3' | 'day7';

interface TypewriterSlogan {
  tagZh: string;
  tagEn: string;
  lineZh: string;
  lineEn: string;
}

const TYPEWRITER_SLOGANS: ReadonlyArray<TypewriterSlogan> = [
  {
    tagZh: '01 / 05 · AI 工程学习主线',
    tagEn: '01 / 05 · AI Engineering Practice',
    lineZh: '先找作答差距，再用新题复测。',
    lineEn: 'Find answer gaps and verify with fresh questions.',
  },
  {
    tagZh: '02 / 05 · 本地源码核证',
    tagEn: '02 / 05 · Local Code Verification',
    lineZh: '直连本地源码，拆穿纸上谈兵。',
    lineEn: 'Verify every answer against your local codebase.',
  },
  {
    tagZh: '03 / 05 · 语音费曼深挖',
    tagEn: '03 / 05 · Voice Feynman Coaching',
    lineZh: '随时开口对练，追问直击盲区。',
    lineEn: 'Practice by voice with deep targeted follow-ups.',
  },
  {
    tagZh: '04 / 05 · 记忆与岗位对标',
    tagEn: '04 / 05 · Memory & Role Alignment',
    lineZh: '记住每处薄弱，精准对标岗位。',
    lineEn: 'Track every weak spot against your target role.',
  },
  {
    tagZh: '05 / 05 · 变体防伪复测',
    tagEn: '05 / 05 · Spaced Blind Retests',
    lineZh: '拒绝刷分注水，隔天变体验真。',
    lineEn: 'Prove real mastery through spaced blind retests.',
  },
];

interface LocalPluginDemoItem {
  id: string;
  name: string;
  tools: number;
  tierLabelZh: string;
  tierLabelEn: string;
  enabled: boolean;
}

const INITIAL_PLUGINS: ReadonlyArray<LocalPluginDemoItem> = [
  {
    id: 'sqlite-profiler',
    name: 'sqlite-profiler',
    tools: 3,
    tierLabelZh: '项目内免问',
    tierLabelEn: 'Workspace',
    enabled: true,
  },
  {
    id: 'git-forensics',
    name: 'git-forensics',
    tools: 4,
    tierLabelZh: '项目内免问',
    tierLabelEn: 'Workspace',
    enabled: true,
  },
  {
    id: 'pptx-arch-reader',
    name: 'pptx-arch-reader',
    tools: 2,
    tierLabelZh: '每次询问',
    tierLabelEn: 'Ask',
    enabled: false,
  },
];

const HEATMAP_MATRIX: ReadonlyArray<ReadonlyArray<number>> = [
  [0, 1, 0, 2, 1, 0, 1, 2],
  [1, 2, 1, 0, 2, 2, 1, 0],
  [0, 1, 2, 2, 1, 0, 2, 2],
  [1, 0, 1, 2, 2, 1, 2, 2],
];

export default function PublicLandingPage() {
  const navigate = useNavigate();
  const locale = useLocale();
  const english = locale === 'en';
  const [theme] = useEditorialTheme();
  const text = (zh: string, en: string) => (english ? en : zh);

  // Reserve the tallest localized line when the typewriter wraps.
  const [sloganIdx, setSloganIdx] = useState(0);
  const currentFullLine = english
    ? TYPEWRITER_SLOGANS[sloganIdx].lineEn
    : TYPEWRITER_SLOGANS[sloganIdx].lineZh;
  const [charCount, setCharCount] = useState(currentFullLine.length);
  const [phase, setPhase] = useState<'typing' | 'hold' | 'deleting'>('hold');

  useEffect(() => {
    setCharCount(currentFullLine.length);
    setPhase('hold');
    // Reset cleanly when language changes so initial paint is readable immediately
  }, [english]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const reduced =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      setCharCount(currentFullLine.length);
      return;
    }

    let timer: ReturnType<typeof setTimeout>;
    if (phase === 'typing') {
      if (charCount < currentFullLine.length) {
        timer = setTimeout(() => setCharCount((c) => c + 1), english ? 72 : 128);
      } else {
        setPhase('hold');
      }
    } else if (phase === 'hold') {
      timer = setTimeout(() => setPhase('deleting'), 4000);
    } else {
      if (charCount > 0) {
        timer = setTimeout(() => setCharCount((c) => c - 1), english ? 30 : 52);
      } else {
        timer = setTimeout(() => {
          const nextIdx = (sloganIdx + 1) % TYPEWRITER_SLOGANS.length;
          const nextLine = english
            ? TYPEWRITER_SLOGANS[nextIdx].lineEn
            : TYPEWRITER_SLOGANS[nextIdx].lineZh;
          setSloganIdx(nextIdx);
          setCharCount(nextLine.length > 0 ? 1 : 0);
          setPhase('typing');
        }, 240);
      }
    }
    return () => clearTimeout(timer);
  }, [charCount, currentFullLine.length, english, phase, sloganIdx]);

  const jumpToSlogan = (idx: number) => {
    const target = TYPEWRITER_SLOGANS[idx];
    if (!target) return;
    setSloganIdx(idx);
    setCharCount((english ? target.lineEn : target.lineZh).length);
    setPhase('hold');
  };

  // 2. 4-Tab Minimal Showcase Scrubber
  const [activeSlide, setActiveSlide] = useState<number>(0);

  // 3. Bento 1: Local Plugins & Domain Packs
  const plugins = INITIAL_PLUGINS;

  // 4. Bento 2: Spaced Blind Retest Calendar & Frosted Veil
  const [retNode, setRetNode] = useState<RetentionNodeKey>('day3');
  const [veilUnveiled, setVeilUnveiled] = useState(false);

  // 5. Bento 3: Tactile Twin & JD Card Stack
  const [frontCardIdx, setFrontCardIdx] = useState<number>(0);
  const cycleDeck = () => setFrontCardIdx((c) => (c + 1) % 3);
  const deckPos = (idx: number): 'front' | 'mid' | 'back' => {
    const offset = (idx - frontCardIdx + 3) % 3;
    return offset === 0 ? 'front' : offset === 1 ? 'mid' : 'back';
  };

  // 6. Bento 4: Local Secret Interception Shield
  const [privacyTier, setPrivacyTier] = useState<PrivacyTier>('workspace');
  const [probeTarget, setProbeTarget] = useState<ProbeTarget>('env');

  // 7. Bento 5: Spoken vs Local Code Verification
  const [feynmanStep, setFeynmanStep] = useState<0 | 1 | 2>(1);
  const [audioPlaying, setAudioPlaying] = useState(false);

  const showcaseSlides = [
    {
      tab: text('费曼伴学', 'Feynman Study'),
      status: text('● 学习示例 · 非设备连接状态', '● Learning example · No device connection'),
      question: text(
        '“多轮 Agent 对话中，固定工具 Schema 为什么有利于前缀缓存？”',
        '“Why can stable tool schemas help prefix caching in multi-turn agents?”',
      ),
      spoken: text(
        '你的口述：“按每轮问题做检索，动态筛出前 5 个工具塞进 tools 列表…”',
        'Your spoken answer: “Retrieve top-5 relevant tools per turn and mutate the tools array…”',
      ),
      diffTitle: text('回答差距示例 · 待本人证据核对', 'Example answer gap · Verify against personal evidence'),
      diffBody: text(
        '工具 Schema 变化可能影响前缀复用；先查证实现与测试，再说明自己的工程取舍。',
        'Schema changes may affect prefix reuse. Verify implementation and tests before explaining your design choices.',
      ),
      codeHeader: text('示意伪代码 · 仅作功能演示', 'Illustrative pseudocode · Example only'),
      codeBody: `# Illustrative pseudocode, not a source observation
TOOLS = fixed_tool_schema()
answer = model.ask(question, tools=TOOLS)
# Verify behavior and latency with your own evidence.`,
    },
    {
      tab: text('语音模考', 'Voice & Code Exam'),
      status: text('● 模考流程示例 · 未执行测试', '● Mock exam example · No test executed'),
      question: text(
        '“手写带半开探测的异步熔断器，并口述高并发下为何不能把网络调用包进互斥锁。”',
        '“Implement a half-open async circuit breaker and explain why network calls stay outside locks.”',
      ),
      spoken: text(
        '桌面端内置 Pyodide WebAssembly 浏览器本地运行器，手机端自动切换为纯口述思路模式。',
        'Desktop runs Python locally in-browser via Pyodide WebAssembly; mobile switches to pure spoken defense.',
      ),
      diffTitle: text('双评委独立盲评', 'Dual-Judge Blind Rubric'),
      diffBody: text(
        '只有闭卷考核与隔天变体盲测达标才点亮能力坐标，日常伴学绝不虚增分数。',
        'Only closed-book exams and spaced blind retests advance mastery scores.',
      ),
      codeHeader: text('Pyodide 浏览器沙箱 · 流程示例', 'Pyodide Browser Sandbox · Illustrative Example'),
      codeBody: `>>> breaker = AsyncCircuitBreaker(threshold=3, reset_timeout=5.0)
>>> await run_probe_suite(breaker)
Example only: run the probe suite locally and review the actual result.`,
    },
    {
      tab: text('分身对标', 'Twin & Role Match'),
      status: text('● 项目复盘示例 · 待本人确认', '● Project review example · Awaiting confirmation'),
      question: text(
        '自动提炼 1 / 3 / 10 分钟三档项目口述稿，并与在投岗位 JD 逐条比对优势与盲区。',
        'Distill 1 / 3 / 10-minute project narratives and map strengths & blind spots against target JDs.',
      ),
      spoken: text(
        '示例：整理已确认的项目优势；缺少本人经历或源码依据时保留待核实。',
        'Example strengths need user-confirmed source evidence.',
      ),
      diffTitle: text('待补盲区 · 提前预警', '1 Blind Spot Flagged Before Interview'),
      diffBody: text(
        '熔断器半开恢复阈值在源码中尚未落地，一键转入费曼伴学提前练熟追问。',
        'Half-open recovery threshold not yet in repo — practice targeted follow-ups before your interview.',
      ),
      codeHeader: text('岗位对标 · AI Agent 工程师（示例）', 'Role Alignment · AI Agent Engineer (Example)'),
      codeBody: `[✓] 主场优势 (04)  恒定网关工具与出站连接池具备完整实测证据
[~] 迁移话术 (02)  单机审计平滑映射至多租户隔离架构表达法
[!] 待补盲区 (01)  半开态并发探测锁粒度需补齐口述预案`,
    },
    {
      tab: text('本地插件', 'Local Plugins'),
      status: text('● 动态调用已冻结', '● Dynamic calls frozen'),
      question: text(
        '本地动态插件调用当前已冻结。已有配置可读取，AI 工程练习继续使用内置能力。',
        'Local dynamic plugin execution is frozen. Installed configuration remains readable; AI engineering uses built-in capabilities.',
      ),
      spoken: text(
        '云端仅同步工具名称与参数结构，可执行代码与数据库全程留在你的本地电脑。',
        'Only parameter schemas sync to the workspace; executable code and data remain on your machine.',
      ),
      diffTitle: text('本机物理隐私护盾', 'Hardcoded Local Secret Shield'),
      diffBody: text(
        '~/.ssh、浏览器凭据与所有 .env 私钥在出站前由本机进程直接阻断。',
        '~/.ssh, browser cookies, and all .env secrets are blocked locally before any outbound byte leaves.',
      ),
      codeHeader: text('本地电脑命令示例 · 只读查看配置', 'Local Computer Example · Read-Only Config'),
      codeBody: `$ interviewbuddy plugin list
Existing plugin configuration remains readable.
Dynamic plugin execution is currently frozen (read-only).`,
    },
  ];

  const curSlide = showcaseSlides[activeSlide] ?? showcaseSlides[0];

  const isHardBlocked = probeTarget === 'ssh' || probeTarget === 'env';
  const privacyStatus = isHardBlocked
    ? {
        blocked: true,
        badge: text('本机已物理阻断', 'Blocked Locally'),
        detail: text(
          '敏感凭据文件在出站前由本机程序拦截，不上传内容（流程演示示例）',
          'Sensitive credential files are blocked locally before any upload (illustrative example)',
        ),
      }
    : privacyTier === 'ask'
      ? {
          blocked: false,
          badge: text('等待跨端单次批准', 'Awaiting Ask Approval'),
          detail: text(
            '需你单次确认授权后才读取该文件（流程演示示例）',
            'Requires your one-time confirmation before reading this file (illustrative example)',
          ),
        }
      : {
          blocked: false,
          badge: text('✓ 只读脱敏放行', '✓ Redacted Read-Only'),
          detail: text(
            '已授权目录内只读脱敏读取（流程演示示例，未发送真实请求）',
            'Read-only redacted preview inside authorized folder (illustrative example, no live request)',
          ),
        };

  const retestSummary: Record<RetentionNodeKey, string> = {
    feynman: text('日常伴学 · 仅记录薄弱点，不计入正式能力分（流程示例）', 'Daily Study · Tracks gaps only without inflating mastery score (example)'),
    day1: text('隔天变体盲测 · 独立评分后核对原失分项（流程示例）', 'Day 1 Variant · Check original gaps after independent grading (example)'),
    day3: text('第 3 天追问 · 以实际作答证据为准（流程示例）', 'Day 3 Follow-Up · Use actual answer evidence (example)'),
    day7: text('第 7 天复测 · 证据不足时保持待评估（流程示例）', 'Day 7 Retest · Insufficient evidence stays unassessed (example)'),
  };

  const deckCards = [
    {
      num: '04',
      brushClass: 'is-emerald',
      title: text('主场优势', 'Verified Strengths'),
      desc: text('示例项目优势，需用本人确认的来源核对。', 'Example strengths require user-confirmed source evidence.'),
    },
    {
      num: '02',
      brushClass: 'is-amber',
      title: text('迁移话术', 'Transfer Framing'),
      desc: text('把单机审计平滑迁移到高并发多租户场景的回答主线。', 'Bridge single-node auditing cleanly to multi-tenant production scale.'),
    },
    {
      num: '01',
      brushClass: 'is-cinnabar',
      title: text('待补盲区', 'Priority Blind Spot'),
      desc: text('熔断器半开恢复阈值尚未写进代码，建议先开口演练。', 'Half-open recovery threshold missing in repo — rehearse before interview.'),
    },
  ];

  const visibleSloganText = currentFullLine.slice(0, charCount);
  const activeSloganMeta = TYPEWRITER_SLOGANS[sloganIdx];

  return (
    <div className="ib-ed-root" data-ib-theme={theme} data-testid="ib-public-landing">
      <div className="ib-ed-grain" aria-hidden="true" />
      <ManuscriptCornerMarks />
      <PublicNavbar activeSection="landing" />

      <main>
        {/* ==================== TYPEWRITER HERO (<= 52 CJK CHARS, SINGLE ACCENT) ==================== */}
        <section className="ib-ed-hero" id="architecture">
          <div className="ib-ed-container ib-ed-hero-grid">
            <div className="ib-tw-hero-copy">
              <h1 className="ib-tw-h1">
                <span className="ib-tw-anchor-line">
                  {text('真正懂你底细的 AI 面试 Agent，', 'Stop reciting canned answers —')}
                </span>
                <span
                  className="ib-tw-dynamic-row"
                  data-testid="ib-hero-typewriter"
                  data-slogan-index={sloganIdx}
                >
                  {TYPEWRITER_SLOGANS.map((item) => (
                    <span
                      key={item.tagEn}
                      className="ib-tw-measure"
                      aria-hidden="true"
                      data-line={english ? item.lineEn : item.lineZh}
                    />
                  ))}
                  <span className="ib-tw-dynamic-text">
                    {visibleSloganText || '\u200B'}
                    <span className="ib-tw-cursor" aria-hidden="true" />
                    {phase === 'hold' && <RedPenUnderline />}
                  </span>
                </span>
              </h1>

              <div className="ib-tw-dots" role="tablist" aria-label={text('核心能力标语切换', 'Core capability slogans')}>
                {TYPEWRITER_SLOGANS.map((item, idx) => (
                  <button
                    key={item.tagEn}
                    type="button"
                    role="tab"
                    aria-selected={idx === sloganIdx}
                    data-testid={`ib-typewriter-dot-${idx}`}
                    className={`ib-tw-dot ${idx === sloganIdx ? 'is-active' : ''}`}
                    onClick={() => jumpToSlogan(idx)}
                    aria-label={english ? item.tagEn : item.tagZh}
                  />
                ))}
                <span className="ib-tw-dot-label">
                  {english ? activeSloganMeta.tagEn : activeSloganMeta.tagZh}
                </span>
              </div>

              <p className="ib-ed-hero-lead">
                {text(
                  '围绕 AI 工程岗位练习作答，核对本人确认的项目依据，再用独立新题验证薄弱项。',
                  'Practice AI engineering answers, check confirmed project evidence, and verify gaps with independent new questions.',
                )}
              </p>

              <div className="ib-ed-hero-cta-row">
                <button
                  type="button"
                  data-testid="ib-hero-start-btn"
                  className="ib-ed-btn-primary ib-ed-btn-lg ib-ed-btn-pill"
                  onClick={() => enterFeynmanWorkspace(navigate)}
                >
                  <span>{text('开始免费伴学', 'Start Free Study')}</span>
                  <span aria-hidden="true">→</span>
                </button>
                <Link
                  to="/docs"
                  className="ib-ed-btn-ghost ib-ed-btn-lg ib-ed-btn-pill"
                >
                  {text('阅读使用文档', 'Read Docs')}
                </Link>
              </div>
            </div>

            <HeroCalibrationArtwork english={english} />
          </div>
        </section>

        {/* ==================== 4-TAB MINIMAL PRODUCT SHOWCASE ==================== */}
        <section className="ib-ed-scrubber-section" aria-label={text('核心工作台预览', 'Product workbench preview')}>
          <div className="ib-ed-container">
            <div className="ib-ed-pill-rail ib-ed-pill-rail--centered" role="tablist">
              {showcaseSlides.map((s, idx) => (
                <button
                  key={s.tab}
                  type="button"
                  role="tab"
                  aria-selected={activeSlide === idx}
                  data-testid={`ib-scrubber-tab-${idx}`}
                  className={`ib-ed-scrub-pill ${activeSlide === idx ? 'is-active' : ''}`}
                  onClick={() => setActiveSlide(idx)}
                >
                  {s.tab}
                </button>
              ))}
            </div>

            <div className="ib-airy-showcase-window" data-testid="ib-scrubber-stage">
              <div className="ib-ed-workbench-grid">
                <div className="ib-airy-showcase-left">
                  <div>
                    <span className="ib-ed-badge ib-ed-badge--online">{curSlide.status}</span>
                  </div>
                  <p className="ib-airy-showcase-q">{curSlide.question}</p>
                  <div className="ib-ed-quote-card">{curSlide.spoken}</div>
                  <div className="ib-ed-critique-card">
                    <strong>{curSlide.diffTitle}</strong>
                    {curSlide.diffBody}
                  </div>
                </div>

                <div className="ib-ed-code-box">
                  <div className="ib-ed-code-head">
                    <span>{curSlide.codeHeader}</span>
                    <span className="ib-airy-code-tag">{text('只读切片', 'Read-Only')}</span>
                  </div>
                  <pre className="ib-ed-code-pre">
                    <code>{curSlide.codeBody}</code>
                  </pre>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* ==================== SECMOMO-CALIBRATED AIRY BENTO (0 EYEBROWS, 80% VISUAL STAGE) ==================== */}
        <section className="ib-ed-bento-section" id="bento">
          <div className="ib-ed-container">
            <div className="ib-airy-section-header">
              <h2 className="ib-ed-section-h2">
                {text('端云协同核心体验', 'Core Edge-Cloud Experience')}
              </h2>
              <p className="ib-airy-section-sub">
                {text(
                  '下方均为交互示例，不代表设备已连接、模型实测或个人能力结果。本地动态插件执行当前已冻结。',
                  'These interactive examples show no live device, model benchmark, or personal mastery results. Local dynamic plugin execution is frozen.',
                )}
              </p>
            </div>

            <div className="ib-airy-bento-grid" id="plugins">
              {/* Card 1 (4-col): Extensible Plugins & Domain Packs */}
              <article className="ib-airy-bento-card ib-airy-col-4" data-testid="ib-bento-plugins">
                <header className="ib-airy-card-head">
                  <h3>{text('AI 工程与历史配置', 'AI Engineering & Historical Configuration')}</h3>
                  <p>{text('AI 工程为当前主线。以下仅为历史插件配置示例，动态调用已冻结。', 'AI engineering is the active track. Historical plugin examples below are frozen for execution.')}</p>
                </header>

                <div className="ib-airy-stage">
                  <div className="ib-airy-plugin-stack">
                    {plugins.map((pl) => (
                      <div key={pl.id} className="ib-airy-row-item">
                        <span className="ib-ed-mono">{pl.name}</span>
                        <button
                          type="button"
                          data-testid={`ib-plugin-toggle-${pl.id}`}
                          className={`ib-ed-plugin-toggle ${pl.enabled ? 'is-on' : 'is-off'}`}
                          disabled={true}
                        >
                          {text('已冻结', 'Frozen')}
                        </button>
                      </div>
                    ))}
                  </div>
                  <div className="ib-airy-stage-foot" data-testid="ib-plugin-kv-telemetry">
                    <span>{text("历史配置示例", "Historical configuration example")}</span>
                    <strong>{text('无实测指标', 'No benchmark measured')}</strong>
                  </div>
                </div>
              </article>

              {/* Card 2 (4-col): Spaced Blind Retest Calendar */}
              <article className="ib-airy-bento-card ib-airy-col-4" data-testid="ib-bento-retest">
                <header className="ib-airy-card-head">
                  <h3>{text('隔天变体防伪复测', 'Spaced Blind Retests')}</h3>
                  <p>{text('伴学不加分，盲测过关才点亮。', 'Study never inflates; blind retests verify.')}</p>
                </header>

                <div className="ib-airy-stage ib-airy-stage--celadon">
                  <div className="ib-airy-heatmap" aria-hidden="true">
                    {HEATMAP_MATRIX.map((row, rIdx) => (
                      <div key={rIdx} className="ib-airy-heatmap-row">
                        {row.map((lv, cIdx) => (
                          <span key={cIdx} className={`ib-airy-cell lv-${lv}`} />
                        ))}
                      </div>
                    ))}
                  </div>

                  <div className="ib-airy-mini-pills">
                    {(['feynman', 'day1', 'day3', 'day7'] as const).map((k) => (
                      <button
                        key={k}
                        type="button"
                        data-testid={`ib-retest-node-${k}`}
                        className={`ib-airy-mini-pill ${retNode === k ? 'is-active' : ''}`}
                        onClick={() => setRetNode(k)}
                      >
                        {k === 'feynman' ? text('伴学', 'Study') : k.toUpperCase()}
                      </button>
                    ))}
                  </div>

                  <div
                    className="ib-airy-veil-strip"
                    data-testid="ib-blind-veil-box"
                    data-unveiled={veilUnveiled ? 'true' : 'false'}
                    onClick={() => setVeilUnveiled((v) => !v)}
                  >
                    <span data-testid="ib-retest-readout" className="ib-airy-sr-readout">
                      {retestSummary[retNode]}
                    </span>
                    <span className="ib-ed-frosted-veil">
                      {text(
                        '追问：“外层超时重试时如何用幂等键避免重复执行？”',
                        'Follow-up: “How does idempotency prevent duplicate side effects on retry?”',
                      )}
                    </span>
                    {!veilUnveiled && (
                      <span className="ib-airy-veil-hint">
                        {text('点击退雾查看追问', 'Click to unveil')}
                      </span>
                    )}
                  </div>
                </div>
              </article>

              {/* Card 3 (4-col): Digital Twin & Role Alignment */}
              <article className="ib-airy-bento-card ib-airy-col-4" data-testid="ib-bento-twin">
                <header className="ib-airy-card-head ib-airy-card-head--row">
                  <div>
                    <h3>{text('数字分身与岗位对标', 'Digital Twin & Role Match')}</h3>
                    <p>{text('自动比对在投 JD 的优势与盲区。', 'Map strengths and gaps against JDs.')}</p>
                  </div>
                  <button
                    type="button"
                    data-testid="ib-deck-flip-btn"
                    className="ib-airy-icon-pill"
                    onClick={cycleDeck}
                  >
                    {frontCardIdx + 1}/3 ↻
                  </button>
                </header>

                <div className="ib-airy-stage ib-airy-stage--sand" onClick={cycleDeck}>
                  <div className="ib-airy-deck">
                    {deckCards.map((card, idx) => (
                      <div
                        key={card.title}
                        data-testid={`ib-deck-card-${idx}`}
                        data-pos={deckPos(idx)}
                        className="ib-ed-deck-card ib-airy-deck-card"
                      >
                        <div className="ib-airy-deck-top">
                          <strong>{card.title}</strong>
                          <span className={`ib-airy-brush-num ${card.brushClass}`}>{card.num}</span>
                        </div>
                        <p>{card.desc}</p>
                      </div>
                    ))}
                  </div>
                </div>
              </article>

              {/* Card 4 (6-col): Local Secret Physical Interception */}
              <article className="ib-airy-bento-card ib-airy-col-6" data-testid="ib-bento-privacy">
                <header className="ib-airy-card-head">
                  <h3>{text('敏感文件本机物理拦截', 'Local Secret Interception')}</h3>
                  <p>{text('代码零上传，密钥在出站前自动阻断。', 'Zero repo upload; secrets blocked locally.')}</p>
                </header>

                <div className="ib-airy-stage">
                  <div className="ib-airy-shield-controls">
                    <div className="ib-airy-mini-pills">
                      {(
                        [
                          ['ask', text('询问', 'Ask')],
                          ['workspace', text('项目内', 'Workspace')],
                          ['global', text('全局', 'Global')],
                        ] as const
                      ).map(([tierKey, label]) => (
                        <button
                          key={tierKey}
                          type="button"
                          data-testid={`ib-privacy-tier-${tierKey}`}
                          className={`ib-airy-mini-pill ${privacyTier === tierKey ? 'is-active' : ''}`}
                          onClick={() => setPrivacyTier(tierKey)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>

                    <div className="ib-airy-mini-pills">
                      {(
                        [
                          ['repo', text('授权项目源码', 'Project Source File')],
                          ['env', '.env'],
                          ['ssh', '~/.ssh/id_rsa'],
                        ] as const
                      ).map(([pKey, label]) => (
                        <button
                          key={pKey}
                          type="button"
                          data-testid={`ib-privacy-probe-${pKey}`}
                          className={`ib-airy-path-chip ${probeTarget === pKey ? 'is-active' : ''}`}
                          onClick={() => setProbeTarget(pKey)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="ib-airy-shield-flow" data-testid="ib-privacy-telemetry">
                    <span className="ib-airy-flow-node">
                      {probeTarget === 'repo'
                        ? text('授权项目源码', 'Project Source File')
                        : probeTarget === 'env'
                          ? '.env'
                          : '~/.ssh/id_rsa'}
                    </span>
                    <span className={`ib-airy-flow-dots ${privacyStatus.blocked ? 'is-blocked' : 'is-ok'}`}>
                      {privacyStatus.blocked ? '· · · · ✕' : '· · · · · · ▸'}
                    </span>
                    <span className={`ib-airy-flow-badge ${privacyStatus.blocked ? 'is-blocked' : 'is-ok'}`}>
                      {privacyStatus.badge}
                    </span>
                    <span className="ib-airy-sr-readout">{privacyStatus.detail}</span>
                  </div>
                </div>
              </article>

              {/* Card 5 (6-col): Spoken vs Local Code Verification */}
              <article className="ib-airy-bento-card ib-airy-col-6" data-testid="ib-bento-feynman">
                <header className="ib-airy-card-head ib-airy-card-head--row">
                  <div>
                    <h3>{text('口述 vs 源码核对', 'Spoken vs Local Code Check')}</h3>
                    <p>{text('一眼揪出嘴上背过、代码没写过。', 'Spot gaps between spoken claims and real code.')}</p>
                  </div>
                  <button
                    type="button"
                    data-testid="ib-feynman-audio-btn"
                    className="ib-airy-icon-pill"
                    onClick={() => setAudioPlaying((v) => !v)}
                  >
                    {audioPlaying ? text('停止示范', 'Stop') : text('▶ 口语示范', '▶ Sample')}
                  </button>
                </header>

                <div className="ib-airy-stage">
                  <div className="ib-airy-mini-pills">
                    {(
                      [
                        [0, text('口述回答', 'Spoken')],
                        [1, text('真实代码 ✓', 'Local Code ✓')],
                        [2, text('改进要点', 'Takeaway')],
                      ] as const
                    ).map(([idx, lbl]) => (
                      <button
                        key={idx}
                        type="button"
                        data-testid={`ib-feynman-step-${idx}`}
                        className={`ib-airy-mini-pill ${feynmanStep === idx ? 'is-active' : ''}`}
                        onClick={() => setFeynmanStep(idx)}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>

                  <div className="ib-airy-diff-rows" data-testid="ib-feynman-panel">
                    {feynmanStep === 0 && (
                      <div className="ib-airy-diff-pill is-warn">
                        <span>{text('口述：“在长事务里挂起等待远程返回…”', 'Spoken: “Hold DB transaction open across WSS…”')}</span>
                        <strong>{text('耗尽连接池', 'Pool Exhaustion')}</strong>
                      </div>
                    )}
                    {feynmanStep === 1 && (
                      <>
                        <div className="ib-airy-diff-pill is-warn">
                          <span>{text('长事务内阻塞等待', 'Long-tx blocking wait')}</span>
                          <strong>{text('口述误区', 'Mismatch')}</strong>
                        </div>
                        <div className="ib-airy-diff-pill is-ok">
                          <span className="ib-ed-mono">示例协议 · 非实时测量</span>
                          <strong>{text('本地实证 ✓', 'Verified ✓')}</strong>
                        </div>
                      </>
                    )}
                    {feynmanStep === 2 && (
                      <div className="ib-airy-diff-pill is-ok">
                        <span>{text('示例：本机授权后只读查询，结果与超时以实际设备回执为准。', 'Example: authorized read-only queries use actual device receipts and timeout results.')}</span>
                        <strong>{text("流程示例", "Flow example")}</strong>
                      </div>
                    )}
                  </div>
                </div>
              </article>
            </div>
          </div>
        </section>
      </main>

      {/* ==================== MINIMAL SINGLE-ROW FOOTER ==================== */}
      <footer className="ib-airy-footer">
        <div className="ib-ed-container ib-ed-footer-bar">
          <span>
            {text(
              'InterviewBuddy · 端云协同 AI 面试实证',
              'InterviewBuddy · Edge-Cloud AI Interview Companion',
            )}
          </span>
          <div className="ib-airy-footer-links">
            <a href="#bento">{text('功能', 'Features')}</a>
            <a href="https://agent-interview.icu/" target="_blank" rel="noopener noreferrer">
              {text('公开题库', 'Questions')}
            </a>
            <Link to="/docs">{text('文档中心', 'Docs')}</Link>
            <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">
              沪ICP备2026066742号-1
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
