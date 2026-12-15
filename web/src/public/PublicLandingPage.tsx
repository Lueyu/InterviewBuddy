import React, { useEffect, useRef, useState } from 'react';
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
    lineZh: '授权后直连本地源码核对。',
    lineEn: 'Check your answer against authorised code.',
  },
  {
    tagZh: '03 / 05 · 语音费曼深挖',
    tagEn: '03 / 05 · Voice Feynman Coaching',
    lineZh: '讲一遍思路，练习应对追问。',
    lineEn: 'Practice by voice with deep targeted follow-ups.',
  },
  {
    tagZh: '04 / 05 · 记忆与岗位对标',
    tagEn: '04 / 05 · Memory & Role Alignment',
    lineZh: '记下薄弱项，对照目标岗位。',
    lineEn: 'Compare your gaps with the role.',
  },
  {
    tagZh: '05 / 05 · 变体防伪复测',
    tagEn: '05 / 05 · Spaced Blind Retests',
    lineZh: '换道新题，独立回答。',
    lineEn: 'Test yourself in a fresh scenario.',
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

function SpokenExample({ english }: { english: boolean }) {
  const [status, setStatus] = useState<'idle' | 'starting' | 'speaking' | 'unavailable'>('idle');
  const active = useRef<SpeechSynthesisUtterance | null>(null);
  const example = english
    ? 'I save the task in a short transaction before calling the device. When the result arrives, I check the version so a late response cannot overwrite a newer answer.'
    : '我先用短事务保存任务，再调用设备。收到结果后，我会核对任务版本，防止迟到的回复覆盖新答案。';

  useEffect(() => {
    // Chrome may populate its list asynchronously on the first call.
    globalThis.speechSynthesis?.getVoices();
    return () => {
      if (!active.current) return;
      active.current = null;
      globalThis.speechSynthesis.cancel();
    };
  }, []);

  useEffect(() => {
    if (status !== 'starting') return;
    const timer = setTimeout(() => {
      if (!active.current) return;
      active.current = null;
      globalThis.speechSynthesis.cancel();
      setStatus('unavailable');
    }, 5000);
    return () => clearTimeout(timer);
  }, [status]);

  function playOrStop() {
    const synth = globalThis.speechSynthesis;
    if (active.current) {
      active.current = null;
      synth.cancel();
      setStatus('idle');
      return;
    }
    try {
      const voice = synth?.getVoices().find((v) => v.localService && v.lang.toLowerCase().startsWith(english ? 'en' : 'zh'));
      if (!voice || synth.speaking || synth.pending) {
        setStatus('unavailable');
        return;
      }
      const utterance = new SpeechSynthesisUtterance(example);
      utterance.voice = voice;
      utterance.lang = voice.lang;
      utterance.onstart = () => {
        if (utterance === active.current) setStatus('speaking');
      };
      const finish = (event: Event) => {
        if (utterance !== active.current) return;
        active.current = null;
        setStatus(event.type === 'end' ? 'idle' : 'unavailable');
      };
      utterance.onend = finish;
      utterance.onerror = finish;
      active.current = utterance;
      setStatus('starting');
      synth.speak(utterance);
    } catch {
      active.current = null;
      setStatus('unavailable');
    }
  }

  return (
    <>
      <header className="ib-airy-card-head ib-airy-card-head--row">
        <div>
          <h3>{english ? 'Check your explanation' : '核对口述与实现'}</h3>
          <p>{english ? 'Where does the transaction end?' : '等待远端结果时，数据库事务结束了吗？'}</p>
        </div>
        <button type="button" data-testid="ib-feynman-audio-btn" className="ib-airy-icon-pill" onClick={playOrStop}>
          {status === 'speaking'
            ? (english ? 'Stop' : '停止示范')
            : status === 'starting'
              ? (english ? 'Cancel' : '取消朗读')
              : (english ? '▶ Sample' : '▶ 口语示范')}
        </button>
      </header>
      {status !== 'idle' && (
        <p role="status" data-testid="ib-feynman-example" className="ib-airy-readout">
          {status === 'unavailable' && (english ? 'This device cannot read the sample aloud. ' : '当前设备无法朗读，请看示范文字。')}
          {example}
        </p>
      )}
    </>
  );
}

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

  const showcaseSlides = [
    {
      tab: text('费曼伴学', 'Study'),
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
      tab: text('语音模考', 'Exams'),
      status: text('● 模考流程示例 · 未执行测试', '● Mock exam example · No test executed'),
      question: text(
        '“手写带半开探测的异步熔断器，并口述高并发下为何不能把网络调用包进互斥锁。”',
        '“Implement a half-open async circuit breaker and explain why network calls stay outside locks.”',
      ),
      spoken: text(
        '手机上先记思路，回到桌面可用 Pyodide 运行 Python 代码。',
        'Note your approach on mobile and run Python with Pyodide on desktop.',
      ),
      diffTitle: text('核对评分依据', 'Review scoring evidence'),
      diffBody: text(
        '提交后，把原答和失分项放在一起看，再用一道新题验证。',
        'Compare your answer with missed criteria, then try a fresh question.',
      ),
      codeHeader: text('Pyodide 浏览器沙箱 · 流程示例', 'Pyodide Browser Sandbox · Illustrative Example'),
      codeBody: `>>> breaker = AsyncCircuitBreaker(threshold=3, reset_timeout=5.0)
>>> await run_probe_suite(breaker)
Example only: run the probe suite locally and review the actual result.`,
    },
    {
      tab: text('岗位对照', 'Roles'),
      status: text('● 项目复盘示例 · 待本人确认', '● Project review example · Awaiting confirmation'),
      question: text(
        '根据确认过的项目经历，对照目标岗位的要求，找出还需要说明的部分。',
        'Compare verified project experience with the job requirements to identify gaps.',
      ),
      spoken: text(
        '示例中已确认我负责监控，还需要补充告警阈值的设计依据。',
        'Example strengths need user-confirmed source evidence.',
      ),
      diffTitle: text('待补盲区 · 提前预警', '1 Blind Spot Flagged Before Interview'),
      diffBody: text(
        '如果熔断器刚进入半开状态，如何控制并发探测数量？',
        'How would you limit concurrent probes as the breaker switches to half-open?',
      ),
      codeHeader: text('岗位对标 · AI Agent 工程师（示例）', 'Role Alignment · AI Agent Engineer (Example)'),
      codeBody: text(
        '已核对 · 我负责连接池监控\n可迁移 · 解释单机和多租户的差异\n待补充 · 半开时如何限制并发探测',
        'Verified · I monitored the connection pool\nTransfer · Explain the differences with multiple tenants\nGap · Limit concurrent half-open probes',
      ),
    },
    {
      tab: text('本地插件', 'Plugins'),
      status: text('● 动态调用已冻结', '● Dynamic calls frozen'),
      question: text(
        '本地动态插件调用当前已冻结。已有配置可读取，AI 工程练习继续使用内置能力。',
        'Local dynamic plugin execution is frozen. Installed configuration remains readable; AI engineering uses built-in capabilities.',
      ),
      spoken: text(
        '可在本机用命令行查看旧配置。',
        'Use the CLI on your computer to inspect existing configuration.',
      ),
      diffTitle: text('本机访问范围', 'Local permissions'),
      diffBody: text(
        '客户端会检查受限路径。分享前仍需核对材料内容。',
        'The client checks restricted paths. Review the material before sharing.',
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
        badge: text('本机已阻断', 'Blocked locally'),
        detail: text(
          '本机拒绝读取该路径，不上传内容。',
          'The local client rejects this path and sends no file content.',
        ),
      }
    : privacyTier === 'ask'
      ? {
          blocked: false,
          badge: text('等待确认', 'Approval needed'),
          detail: text(
            '先检查请求的范围，再决定是否允许本次读取。',
            'Requires your one-time confirmation before reading this file (illustrative example)',
          ),
        }
      : {
          blocked: false,
          badge: text('允许只读', 'Read only'),
          detail: text(
            '示例中的文件已经授权。撤回权限后，需要重新授权才能读取。',
            'The example file has permission. Once revoked, a new grant is required.',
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
      title: text('项目优势', 'Strengths'),
      desc: text('示例项目优势，需用本人确认的来源核对。', 'Example strengths require user-confirmed source evidence.'),
    },
    {
      num: '02',
      brushClass: 'is-amber',
      title: text('经验迁移', 'Transfer Framing'),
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
                  {text('为 AI 工程面试做准备，', 'Stop reciting canned answers —')}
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
                  <span>{text('开始伴学', 'Start studying')}</span>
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
                  <h3>{text('用新题复测', 'Spaced Blind Retests')}</h3>
                  <p>{text('先练习，再独立回答一道新题。', 'Practise, then answer a new question independently.')}</p>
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
                        aria-pressed={retNode === k}
                      className={`ib-airy-mini-pill ${retNode === k ? 'is-active' : ''}`}
                        onClick={() => {
                        setRetNode(k);
                        setVeilUnveiled(false);
                      }}
                      >
                        {k === 'feynman' ? text('伴学', 'Study') : text('第' + k.slice(3) + '天', 'Day ' + k.slice(3))}
                      </button>
                    ))}
                  </div>

                  <span data-testid="ib-retest-readout" className="ib-airy-readout" aria-live="polite">
                    {retestSummary[retNode]}
                  </span>
                  <button
                    type="button"
                    className="ib-airy-veil-strip"
                    data-testid="ib-blind-veil-box"
                    data-unveiled={veilUnveiled ? 'true' : 'false'}
                    aria-expanded={veilUnveiled}
                    onClick={() => setVeilUnveiled((v) => !v)}
                  >
                    {veilUnveiled
                      ? text('怎样用幂等键防止重试产生重复写入？', 'How would an idempotency key prevent duplicate writes on retry?')
                      : text('查看追问', 'Show follow-up')}
                  </button>
                </div>
              </article>

              {/* Card 3 (4-col): Digital Twin & Role Alignment */}
              <article className="ib-airy-bento-card ib-airy-col-4" data-testid="ib-bento-twin">
                <header className="ib-airy-card-head ib-airy-card-head--row">
                  <div>
                    <h3>{text('项目与岗位对照', 'Projects and job requirements')}</h3>
                    <p>{text('核对已确认的优势和待补充的细节。', 'Check verified strengths and missing details.')}</p>
                  </div>
                  <button
                    type="button"
                    data-testid="ib-deck-flip-btn"
                    aria-label={text('下一张岗位对照卡', 'Next comparison card')}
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
                        aria-hidden={idx !== frontCardIdx}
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
                  <h3>{text('文件访问示例', 'File access example')}</h3>
                  <p>{text('选择权限和文件，查看示例结果。', 'Choose a permission and a file to preview the result.')}</p>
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
                          aria-pressed={privacyTier === tierKey}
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
                          aria-pressed={probeTarget === pKey}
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
                  </div>
                  <span className="ib-airy-readout" aria-live="polite">{privacyStatus.detail}</span>
                </div>
              </article>

              {/* Card 5 (6-col): Spoken vs Local Code Verification */}
              <article className="ib-airy-bento-card ib-airy-col-6" data-testid="ib-bento-feynman">
                <SpokenExample key={locale} english={english} />

                <div className="ib-airy-stage">
                  <div className="ib-airy-mini-pills">
                    {(
                      [
                        [0, text('口述回答', 'Spoken')],
                        [1, text('核对实现', 'Check')],
                        [2, text('改进要点', 'Takeaway')],
                      ] as const
                    ).map(([idx, lbl]) => (
                      <button
                        key={idx}
                        type="button"
                        data-testid={`ib-feynman-step-${idx}`}
                        className={`ib-airy-mini-pill ${feynmanStep === idx ? 'is-active' : ''}`}
                        aria-pressed={feynmanStep === idx}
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
                          <span>{text('提交后再发起设备请求', 'Commit before contacting the device')}</span>
                          <strong>{text('参考做法', 'Example')}</strong>
                        </div>
                      </>
                    )}
                    {feynmanStep === 2 && (
                      <div className="ib-airy-diff-pill is-ok">
                        <span>{text('核对设备回执时，确认任务版本仍与请求一致。', 'Check that the receipt still matches the requested task version.')}</span>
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
