import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  authApi,
  AuthRequestError,
  FALLBACK_DOMAIN_PACKS,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type DomainPackItem,
  type IndustryCategoryItem,
  type SeniorityLevelItem,
  type StarterPackPayload,
} from '../../api/auth';
import { useLocale } from '../../i18n';
import { BrandEmblem } from '../kit/BrandEmblem';
import { Icon } from '../kit/Icon';
import { uploadProjectMaterial } from '../kit/safeMaterialUpload';
import { useIsMobile, useMobileKeyboardOpen } from '../mobile/useMobileViewport';
import {
  AI_ENGINEERING_PACK_ID,
  CONSULTING_PACK_ID,
  oppositeTrackRegisterPath,
  resolvePackCapabilities,
} from '../packCapabilities';
import { LocalModelSetupPanel } from '../settings/ModelsRegistryPanel';
import { useOnboarding } from './OnboardingContext';

const FALLBACK_INDUSTRIES: IndustryCategoryItem[] = [
  {
    key: 'tech_ai',
    zh_name: '互联网技术 / AI 工程',
    en_name: 'Tech & AI Engineering',
    zh_desc: '练系统设计、AI 工程实战、编程题与项目深度追问',
    en_desc: 'Practice system design, AI engineering, coding & project deep dives',
    default_practical_format: 'code',
    show_repo_connector: true,
    role_suggestions: [
      { zh: 'AI Agent 应用开发工程师', en: 'AI Agent Application Engineer' },
      { zh: '后端 / 分布式系统工程师', en: 'Backend & Distributed Systems Engineer' },
      { zh: '全栈 / 前端研发工程师', en: 'Full-Stack / Frontend Engineer' },
      { zh: '数据工程 / 算法工程师', en: 'Data / ML Engineer' },
    ],
    focus_directions: [
      { zh: '系统架构与高并发设计', en: 'System Architecture & Concurrency' },
      { zh: '知识检索与评测调优', en: 'Retrieval & Evaluation' },
      { zh: '智能体编排与工具调用', en: 'Agent Orchestration & Tooling' },
      { zh: '核心代码实现与工程质量', en: 'Code Implementation & Quality' },
      { zh: '生产稳定性与故障排障', en: 'Reliability & Troubleshooting' },
    ],
  },
  {
    key: 'management_consulting',
    zh_name: '管理咨询 / 战略 BA',
    en_name: 'Management Consulting & Strategy BA',
    zh_desc: '练 MECE 商业案例、市场估算、图表解读与 PEI 行为面',
    en_desc: 'Practice MECE cases, Market Sizing, exhibit reading & PEI stories',
    default_practical_format: 'case_proposal',
    show_repo_connector: false,
    role_suggestions: [
      { zh: '管理咨询顾问', en: 'Management Consultant' },
      { zh: '战略与商业分析顾问', en: 'Strategy & Business Analyst' },
      { zh: '企业数字化转型顾问', en: 'Digital Transformation Consultant' },
      { zh: '投行 / PE / 商业尽调分析师', en: 'IB / PE / Commercial DD Analyst' },
    ],
    focus_directions: [
      { zh: 'MECE 商业案例拆解', en: 'MECE Case Structuring' },
      { zh: '市场规模测算 (Sizing)', en: 'Market Sizing & Estimation' },
      { zh: '财务三表与估值建模', en: 'Financial Statements & Valuation' },
      { zh: '商业尽调与增长诊断', en: 'Commercial DD & Growth Diagnosis' },
      { zh: '高管汇报与金字塔表达', en: 'Executive Synthesis & Pyramid Principle' },
    ],
  },
];

const LEGACY_INDUSTRY_ALIASES: Record<string, string> = {
  finance_consulting: 'management_consulting',
  finance: 'management_consulting',
  consulting: 'management_consulting',
  product_design: 'management_consulting',
  product: 'management_consulting',
  marketing_sales: 'management_consulting',
  public_education: 'management_consulting',
  healthcare_bio: 'management_consulting',
  medical: 'management_consulting',
  hardware_supply: 'management_consulting',
  corporate_functions: 'management_consulting',
  law: 'management_consulting',
  design: 'management_consulting',
  general: 'tech_ai',
};

function normalizeIndustryKey(raw: string | null | undefined, available: IndustryCategoryItem[]): string {
  const cleaned = (raw || '').trim().toLowerCase();
  const mapped = LEGACY_INDUSTRY_ALIASES[cleaned] ?? cleaned;
  if (available.some((ind) => ind.key === mapped)) return mapped;
  return available[0]?.key ?? 'tech_ai';
}

const FALLBACK_SENIORITY: SeniorityLevelItem[] = [
  { id: 'intern_grad', zh: '实习 / 应届校招', en: 'Intern / New Grad', target_level: 2.5 },
  { id: 'junior_1_3', zh: '初级 · 1-3 年', en: 'Junior · 1-3 YOE', target_level: 3.0 },
  { id: 'senior_3_5', zh: '高级 / 骨干 · 3-5 年', en: 'Senior · 3-5 YOE', target_level: 3.8 },
  { id: 'staff_5_plus', zh: '资深 / 专家 · 5 年+', en: 'Staff / Principal · 5+ YOE', target_level: 4.3 },
  { id: 'lead_mgmt', zh: '管理 / 团队负责人', en: 'Manager / Team Lead', target_level: 4.5 },
];

const FORMAT_BADGE_LABELS: Record<string, { zh: string; en: string }> = {
  single_choice: { zh: '单选题', en: 'Single Choice' },
  mcq: { zh: '单选题', en: 'Single Choice' },
  multi_choice: { zh: '多选题', en: 'Multi Choice' },
  fill_blank: { zh: '行内填空', en: 'Fill Blank' },
  spot_bug: { zh: '情境排错', en: 'Diagnosis' },
  open: { zh: '自由问答', en: 'Open Response' },
  code: { zh: '代码设计', en: 'Code & Design' },
  case_proposal: { zh: '案例推演', en: 'Case Proposal' },
};

export function OnboardingWizard() {
  const mobile = useIsMobile();
  useMobileKeyboardOpen(mobile, { revealField: true });
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const { state, loading, refresh, saveProfile, markExperienceImported, completeWizard, skipWizard } =
    useOnboarding();

  const rawIndustries = state?.industries?.length ? state.industries : FALLBACK_INDUSTRIES;
  const supported = rawIndustries.filter(
    (ind) => ind.key === 'tech_ai' || ind.key === 'management_consulting',
  );
  const industries = supported.length >= 2 ? supported : FALLBACK_INDUSTRIES;
  const seniorityLevels = state?.seniority_levels?.length ? state.seniority_levels : FALLBACK_SENIORITY;

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const currentStepRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const main = currentStepRef.current;
    main?.focus({ preventScroll: true });
    main?.parentElement?.scrollIntoView({ block: 'start', behavior: 'instant' });
  }, [step]);

  const [packCatalog, setPackCatalog] = useState<DomainPackItem[]>(() => [...FALLBACK_DOMAIN_PACKS]);
  const [draftIndustryKey, setDraftIndustryKey] = useState<string | null>(null);
  const [draftTargetRole, setDraftTargetRole] = useState<string | null>(null);
  const [draftTargetLevel, setDraftTargetLevel] = useState<string | null>(null);
  const [customLevelLabel, setCustomLevelLabel] = useState('');
  const [jdExcerpt, setJdExcerpt] = useState('');
  const [draftFocusDomains, setDraftFocusDomains] = useState<string[] | null>(null);
  const [customDirectionInput, setCustomDirectionInput] = useState('');
  const [savingStep1, setSavingStep1] = useState(false);
  const [lockConflictMsg, setLockConflictMsg] = useState<string | null>(null);
  const [progressFailed, setProgressFailed] = useState(false);

  const [localModelReady, setLocalModelReady] = useState(false);
  const [experienceDraft, setExperienceDraft] = useState('');
  const [experienceSaved, setExperienceSaved] = useState(false);
  const [savedExperienceDraft, setSavedExperienceDraft] = useState<string | null>(null);
  const [experienceUploadStatus, setExperienceUploadStatus] = useState<string | null>(null);
  const [uploadingExperienceFile, setUploadingExperienceFile] = useState(false);
  const obFileInputRef = useRef<HTMLInputElement | null>(null);

  const [starterPack, setStarterPack] = useState<StarterPackPayload | null>(null);
  const [generatingPack, setGeneratingPack] = useState(false);
  const [finishing, setFinishing] = useState(false);

  const profileTouchedRef = useRef(false);
  const hydratedWorkspaceIdRef = useRef<number | null>(null);

  useEffect(() => {
    let mounted = true;
    void fetchDomainPacksCatalog().then((res) => {
      if (mounted && res.packs.length > 0) setPackCatalog(res.packs);
    });
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    if (!state) return;
    const wsId = state.workspace?.id ?? null;
    if (wsId !== hydratedWorkspaceIdRef.current) {
      const switched = hydratedWorkspaceIdRef.current !== null;
      hydratedWorkspaceIdRef.current = wsId;
      if (switched) {
        profileTouchedRef.current = false;
        setDraftIndustryKey(null);
        setDraftTargetRole(null);
        setDraftTargetLevel(null);
        setDraftFocusDomains(null);
      }
    }
    if (!profileTouchedRef.current) {
      if (state.onboarding.custom_level_label) setCustomLevelLabel(state.onboarding.custom_level_label);
      if (state.onboarding.jd_excerpt) setJdExcerpt(state.onboarding.jd_excerpt);
    }
  }, [state]);

  const serverCaps = resolvePackCapabilities({ onboarding: state });
  const serverIndustryKey = state
    ? serverCaps.packId === CONSULTING_PACK_ID
      ? 'management_consulting'
      : normalizeIndustryKey(state.workspace?.industry_key, industries)
    : 'tech_ai';
  const serverIndMeta = industries.find((i) => i.key === serverIndustryKey) ?? industries[0];
  const serverTargetRole =
    state?.workspace?.target_role?.trim() ||
    (serverIndMeta.role_suggestions[0]
      ? english
        ? serverIndMeta.role_suggestions[0].en
        : serverIndMeta.role_suggestions[0].zh
      : 'AI Agent 应用开发工程师');
  const rawServerLevel = state?.workspace?.target_level ?? '';
  const serverTargetLevel =
    rawServerLevel === 'P5'
      ? 'junior_1_3'
      : rawServerLevel === 'P6'
        ? 'senior_3_5'
        : rawServerLevel === 'P7'
          ? 'staff_5_plus'
          : rawServerLevel === 'P8'
            ? 'lead_mgmt'
            : rawServerLevel || 'senior_3_5';
  const serverFocusDomains =
    state?.onboarding?.focus_domains && state.onboarding.focus_domains.length > 0
      ? state.onboarding.focus_domains
      : serverIndMeta.focus_directions.slice(0, 3).map((d) => (english ? d.en : d.zh));

  const industryKey = draftIndustryKey ?? serverIndustryKey;
  const targetRole = draftTargetRole ?? serverTargetRole;
  const targetLevel = draftTargetLevel ?? serverTargetLevel;
  const focusDomains = draftFocusDomains ?? serverFocusDomains;
  const setIndustryKey = setDraftIndustryKey;
  const setTargetRole = setDraftTargetRole;
  const setTargetLevel = setDraftTargetLevel;
  const setFocusDomains = (next: string[] | ((prev: string[]) => string[])) => {
    setDraftFocusDomains((prev) =>
      typeof next === 'function' ? next(prev ?? serverFocusDomains) : next,
    );
  };
  const isPackLocked = serverCaps.isPackLocked;
  const effectiveIndustryKey = isPackLocked
    ? serverCaps.isConsulting
      ? 'management_consulting'
      : 'tech_ai'
    : industryKey;
  const activeIndustry = industries.find((ind) => ind.key === effectiveIndustryKey) ?? industries[0];
  const activePack = resolveActivePack(packCatalog, {
    packId: isPackLocked ? serverCaps.packId : effectiveIndustryKey === 'management_consulting' ? CONSULTING_PACK_ID : AI_ENGINEERING_PACK_ID,
    industryKey: effectiveIndustryKey,
    showRepoConnector: activeIndustry.show_repo_connector,
  });
  const isConsulting = activePack.id === CONSULTING_PACK_ID || effectiveIndustryKey === 'management_consulting';

  const llmConfigured = Boolean(
    localModelReady ||
      state?.llm?.configured ||
      (state?.llm as { ready?: boolean } | undefined)?.ready,
  );

  function handleSelectIndustry(ind: IndustryCategoryItem) {
    if (isPackLocked) return;
    profileTouchedRef.current = true;
    setLockConflictMsg(null);
    if (industryKey !== ind.key) setStarterPack(null);
    setIndustryKey(ind.key);
    const defaultRole = english ? ind.role_suggestions[0]?.en : ind.role_suggestions[0]?.zh;
    if (defaultRole) setTargetRole(defaultRole);
    setFocusDomains(ind.focus_directions.slice(0, 3).map((d) => (english ? d.en : d.zh)));
  }

  function toggleDomain(label: string) {
    profileTouchedRef.current = true;
    setFocusDomains((prev) =>
      prev.includes(label) ? prev.filter((item) => item !== label) : [...prev, label].slice(0, 8),
    );
  }

  function handleAddCustomDirection() {
    const val = customDirectionInput.trim();
    if (!val) return;
    profileTouchedRef.current = true;
    if (!focusDomains.includes(val) && focusDomains.length < 8) {
      setFocusDomains((prev) => [...prev, val]);
    }
    setCustomDirectionInput('');
  }

  async function handleStep1Next() {
    setSavingStep1(true);
    setProgressFailed(false);
    setLockConflictMsg(null);
    try {
      const fallbackRole = english
        ? activeIndustry.role_suggestions[0]?.en || 'Target Role'
        : activeIndustry.role_suggestions[0]?.zh || '目标岗位';
      const effectiveDomains =
        focusDomains.length > 0
          ? focusDomains
          : activeIndustry.focus_directions.slice(0, 3).map((d) => (english ? d.en : d.zh));
      await saveProfile({
        pack_id: activePack.id,
        industry_key: effectiveIndustryKey,
        target_role: targetRole.trim() || fallbackRole,
        target_level: targetLevel || 'senior_3_5',
        custom_level_label: customLevelLabel.trim() || null,
        jd_excerpt: jdExcerpt.trim() || null,
        focus_domains: effectiveDomains,
      });
      setStep(2);
    } catch (err) {
      if (err instanceof AuthRequestError && (err.status === 409 || err.code === 'PACK_BINDING_LOCKED')) {
        setLockConflictMsg(
          err.message ||
            text(
              '当前账号已锁定求职方向；如需备战其他方向，请新建账号。',
              'This account is locked to its career track. Create a new account to switch tracks.',
            ),
        );
      } else {
        setProgressFailed(true);
      }
    } finally {
      setSavingStep1(false);
    }
  }

  const triggerStarterPackGeneration = useCallback(async () => {
    if (!llmConfigured || generatingPack) return;
    setGeneratingPack(true);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force: false });
      setStarterPack(res);
    } catch {
      /* non-blocking: user can still enter workspace immediately */
    } finally {
      setGeneratingPack(false);
    }
  }, [llmConfigured, generatingPack]);

  useEffect(() => {
    if (step === 3 && llmConfigured && !starterPack && !generatingPack) {
      void triggerStarterPackGeneration();
    }
  }, [step, llmConfigured, starterPack, generatingPack, triggerStarterPackGeneration]);

  async function uploadExperienceFile(
    file: File,
    source: 'file' | 'paste' = 'file',
    pastedText?: string,
  ): Promise<boolean> {
    setUploadingExperienceFile(true);
    setExperienceUploadStatus(null);
    try {
      await uploadProjectMaterial(file);
      await markExperienceImported();
      if (source === 'paste' && pastedText !== undefined) {
        setExperienceDraft(pastedText);
        setSavedExperienceDraft(pastedText);
      }
      setExperienceSaved(true);
      setExperienceUploadStatus(
        text('已保存经历材料并关联到你的备战档案。', 'Experience saved to your prep dossier.'),
      );
      return true;
    } catch (err) {
      setExperienceUploadStatus(
        err instanceof Error
          ? err.message
          : text('未能确认资料保存，请重试。', 'Could not confirm material save. Please retry.'),
      );
      return false;
    } finally {
      setUploadingExperienceFile(false);
      if (obFileInputRef.current) obFileInputRef.current.value = '';
    }
  }

  async function handleStep2Next(skipWithSample = false) {
    if (uploadingExperienceFile) return;
    if (!skipWithSample && experienceDraft.trim() && experienceDraft !== savedExperienceDraft) {
      const pasted = experienceDraft.trim();
      const ok = await uploadExperienceFile(
        new File([pasted], 'experience-notes.txt', { type: 'text/plain;charset=utf-8' }),
        'paste',
        pasted,
      );
      if (ok) setStep(3);
      return;
    }
    setStep(3);
  }

  async function handleFinish(destination = '/chat', skip = false) {
    if (finishing) return;
    setFinishing(true);
    setProgressFailed(false);
    try {
      if (skip) await skipWizard();
      else await completeWizard(destination);
    } catch {
      setProgressFailed(true);
    } finally {
      setFinishing(false);
    }
  }

  const candidateDirections = activeIndustry.focus_directions.map((d) => (english ? d.en : d.zh));
  const customOnlyDirections = focusDomains.filter((d) => !candidateDirections.includes(d));
  const activeSeniority = seniorityLevels.find((l) => l.id === targetLevel);
  const trackDisplayName = isConsulting
    ? text('管理咨询 / 战略 BA', 'Management Consulting & Strategy BA')
    : text('互联网技术 / AI 工程', 'Tech & AI Engineering');

  if (loading && !state) {
    return (
      <div className="cp-ob-page" data-testid="cp-onboarding-wizard-loading" role="status" aria-live="polite">
        <header className="cp-ob-topbar">
          <div className="cp-ob-brand">
            <BrandEmblem size={28} />
            <span>InterviewBuddy</span>
          </div>
        </header>
        <main className="cp-ob-main">
          <section className="cp-ob-card">
            <p className="cp-ob-footer-hint">{text('正在加载求职方向与工作台配置…', 'Loading your career track & workspace…')}</p>
          </section>
        </main>
      </div>
    );
  }

  return (
    <div className="cp-ob-page" data-testid="cp-onboarding-wizard">
      <header className="cp-ob-topbar">
        <div className="cp-ob-brand">
          <BrandEmblem size={28} />
          <span>InterviewBuddy</span>
        </div>

        <nav className="cp-ob-stepper" aria-label={text('新手向导步骤', 'Setup steps')}>
          {[
            { n: 1 as const, zh: '求职方向', en: 'Career Track' },
            { n: 2 as const, zh: '放一份经历', en: 'Experience' },
            { n: 3 as const, zh: '工作台就绪', en: 'Ready' },
          ].map((item) => (
            <button
              key={item.n}
              type="button"
              className={`cp-ob-step-pill${step === item.n ? ' is-active' : step > item.n ? ' is-done' : ''}`}
              aria-current={step === item.n ? 'step' : undefined}
              disabled={item.n >= step || savingStep1 || finishing || uploadingExperienceFile}
              onClick={() => setStep(item.n)}
            >
              <span className="cp-ob-step-num">{step > item.n ? '✓' : item.n}</span>
              <span>{text(item.zh, item.en)}</span>
            </button>
          ))}
        </nav>

        <button
          type="button"
          className="cp-ob-skip-btn"
          disabled={finishing || savingStep1 || uploadingExperienceFile}
          onClick={() => void handleFinish('/chat', true)}
        >
          {text('跳过向导 →', 'Skip →')}
        </button>
      </header>

      <main
        className="cp-ob-main"
        ref={currentStepRef}
        tabIndex={-1}
        onFocus={({ target }) => {
          if (mobile && target.matches('input:not([type="file"]), textarea')) {
            target.scrollIntoView({ block: 'nearest', behavior: 'instant' });
          }
        }}
      >
        {progressFailed && (
          <p role="alert" className="cp-auth-alert">
            {text('未能保存向导进度，请检查连接后重试。', 'Could not save progress. Check your connection and retry.')}
          </p>
        )}

        {step === 1 && (
          <section className="cp-ob-card" aria-label={text('选择你的求职方向', 'Choose your career track')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text('Step 1 / 3 · 选择你的求职方向', 'Step 1 / 3 · Choose Career Track')}
              </span>
              <h1>{text('选择你的求职方向', 'Choose your career track')}</h1>
              <p data-testid="cp-ob-binding-notice">
                {text(
                  '每个账号专注绑定一个求职方向，保证题库、画像与长期记忆纯净；换方向建议新建账号。',
                  'Each account binds one career track to keep your question bank, profile, and memory uncontaminated. Create a new account to prepare for another track.',
                )}
              </p>
            </div>

            {lockConflictMsg && (
              <div className="cp-auth-alert" role="alert" data-testid="cp-ob-lock-conflict">
                <span>{lockConflictMsg}</span>{' '}
                <Link to={oppositeTrackRegisterPath(serverCaps.packId)} className="cp-auth-link-btn">
                  {text('换方向？新建账号 →', 'Switch track? Create new account →')}
                </Link>
              </div>
            )}

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('1. 求职方向', '1. Career track')}</span>
              {isPackLocked ? (
                <div className="cp-ob-locked-track-card" data-testid="cp-ob-pack-locked-badge" role="status">
                  <div className="cp-ob-locked-track-main">
                    <span className="cp-ob-locked-pill">{text('已绑定方向', 'Bound track')}</span>
                    <strong>{trackDisplayName}</strong>
                  </div>
                  <p>{text(serverCaps.packBinding.message_zh, serverCaps.packBinding.message_en)}</p>
                  <Link
                    to={oppositeTrackRegisterPath(serverCaps.packId)}
                    className="cp-auth-link-btn"
                    data-testid="cp-ob-switch-account-link"
                  >
                    {text('换方向？新建账号 →', 'Switch track? New account →')}
                  </Link>
                </div>
              ) : (
                <div className="cp-ob-industry-grid" role="radiogroup" aria-label={text('选择求职方向', 'Choose career track')}>
                  {industries.map((ind) => {
                    const active = ind.key === effectiveIndustryKey;
                    const isMc = ind.key === 'management_consulting';
                    return (
                      <button
                        key={ind.key}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        data-testid={`cp-industry-${ind.key}`}
                        className={`cp-ob-industry-card${active ? ' is-active' : ''}`}
                        onClick={() => handleSelectIndustry(ind)}
                      >
                        <div className="cp-ob-industry-top">
                          <strong>{english ? ind.en_name : ind.zh_name}</strong>
                          <span className="cp-ob-industry-fmt">
                            {isMc ? text('商业案例与 PEI', 'Cases & PEI') : text('代码与项目实战', 'Code & Systems')}
                          </span>
                        </div>
                        <small>
                          {isMc
                            ? text('练 MECE 商业案例、市场估算、图表解读与 PEI 行为面', 'Practice MECE cases, Market Sizing, exhibit reading & PEI')
                            : text('练系统设计、AI 工程实战、代码题与项目深度追问', 'Practice system design, AI engineering, coding & project deep dives')}
                        </small>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('2. 目标岗位', '2. Target role')}</span>
              <div className="cp-ob-chip-row">
                {activeIndustry.role_suggestions.map((preset) => {
                  const val = text(preset.zh, preset.en);
                  const active = targetRole.trim() === preset.zh || targetRole.trim() === preset.en;
                  return (
                    <button
                      key={preset.en}
                      type="button"
                      className={`cp-ob-chip${active ? ' is-active' : ''}`}
                      onClick={() => {
                        profileTouchedRef.current = true;
                        setTargetRole(val);
                      }}
                    >
                      {val}
                    </button>
                  );
                })}
              </div>
              <input
                type="text"
                aria-label={text('自定义目标岗位', 'Custom target role')}
                className="cp-auth-input"
                value={targetRole}
                onChange={(e) => {
                  profileTouchedRef.current = true;
                  setTargetRole(e.target.value);
                }}
                placeholder={
                  isConsulting
                    ? text('输入目标岗位，如 管理咨询顾问 / 商业分析', 'e.g. Management Consultant / Strategy BA')
                    : text('输入目标岗位，如 AI 应用工程师 / 后端研发', 'e.g. AI Application Engineer / Backend')
                }
              />
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('3. 当前阶段', '3. Experience level')}</span>
              <div className="cp-ob-level-seg" role="radiogroup" aria-label={text('目标资历阶段', 'Seniority stage')}>
                {seniorityLevels.map((lvl) => (
                  <button
                    key={lvl.id}
                    type="button"
                    role="radio"
                    aria-checked={targetLevel === lvl.id}
                    className={targetLevel === lvl.id ? 'is-active' : ''}
                    onClick={() => {
                      profileTouchedRef.current = true;
                      setTargetLevel(lvl.id);
                    }}
                  >
                    {text(lvl.zh, lvl.en)}
                  </button>
                ))}
              </div>
            </div>

            <details className="cp-ob-optional-details">
              <summary className="cp-ob-optional-summary">
                {text('更多细化设置（练习专题与岗位 JD，选填）', 'More options: focus topics & JD (optional)')}
              </summary>
              <div className="cp-ob-optional-body">
                <div className="cp-ob-section">
                  <span className="cp-ob-section-label">{text('重点练习方向（可多选）', 'Focus topics')}</span>
                  <div className="cp-ob-domain-grid">
                    {[...candidateDirections, ...customOnlyDirections].map((label) => {
                      const selected = focusDomains.includes(label);
                      return (
                        <button
                          key={label}
                          type="button"
                          className={`cp-ob-domain-card${selected ? ' is-selected' : ''}`}
                          aria-pressed={selected}
                          onClick={() => toggleDomain(label)}
                        >
                          <span className="cp-ob-domain-check" aria-hidden="true">
                            {selected ? <Icon name="check" size={11} /> : null}
                          </span>
                          <span>{label}</span>
                        </button>
                      );
                    })}
                  </div>
                  <div className="cp-ob-custom-dir-row">
                    <input
                      type="text"
                      maxLength={60}
                      className="cp-auth-input"
                      aria-label={text('添加自定义学习方向', 'Add custom study direction')}
                      value={customDirectionInput}
                      onChange={(e) => setCustomDirectionInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          handleAddCustomDirection();
                        }
                      }}
                      placeholder={
                        isConsulting
                          ? text('输入想练的案例主题，回车添加', 'Add a case topic and press Enter')
                          : text('输入想练的技术专题，回车添加', 'Add a topic and press Enter')
                      }
                    />
                    <button type="button" className="cp-auth-secondary-btn" onClick={handleAddCustomDirection}>
                      {text('+ 添加', '+ Add')}
                    </button>
                  </div>
                </div>

                <div className="cp-ob-section">
                  <label className="cp-ob-section-label" htmlFor="cp-ob-jd-input">
                    {text('目标岗位要求摘要（选填）', 'Target role JD excerpt (optional)')}
                  </label>
                  <textarea
                    id="cp-ob-jd-input"
                    rows={3}
                    maxLength={4000}
                    className="cp-auth-input"
                    value={jdExcerpt}
                    onChange={(e) => setJdExcerpt(e.target.value)}
                    placeholder={text('粘贴目标岗位职责与要求摘要…', 'Paste key role responsibilities…')}
                  />
                </div>
              </div>
            </details>
          </section>
        )}

        {step === 2 && (
          <section className="cp-ob-card" data-testid="cp-ob-experience-step" aria-label={text('放一份经历或直接开练', 'Share an experience or start with a sample')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text('Step 2 / 3 · 放一份经历或直接开练（完全可选）', 'Step 2 / 3 · Share Experience (Optional)')}
              </span>
              <h2>{text('放一份经历，或先用示例直接开练', 'Share an experience, or jump straight in')}</h2>
              <p>
                {isConsulting
                  ? text(
                      '放一段简历或商业项目经历，AI 面试官会贴合你的背景来追问 PEI 与案例；不填也能直接开练。',
                      'Paste a resume or case highlight for tailored PEI and case probes — or skip and start immediately.',
                    )
                  : text(
                      '放一段简历或代表项目经历，AI 面试官会围绕你的真实经历出题追问；不填也能直接开练。',
                      'Paste a resume or project summary for tailored probes — or skip and start immediately.',
                    )}
              </p>
            </div>

            {llmConfigured ? (
              <div className="cp-ob-ready-banner cp-ob-ready-banner--calm" role="status" data-testid="cp-ob-llm-ready-note">
                <span className="cp-ob-ready-icon">
                  <Icon name="shield-check" size={16} />
                </span>
                <div className="cp-ob-ready-copy">
                  <strong>{text('AI 面试官已就绪，无需额外配置', 'AI interviewer is ready — no setup needed')}</strong>
                  <span>{text('现在可以直接开始模拟面试与逐题反馈', 'Ready for live practice and detailed feedback right away')}</span>
                </div>
              </div>
            ) : (
              <div className="cp-ob-model-prompt" data-testid="cp-ob-model-prompt">
                <div className="cp-ob-model-prompt-head">
                  <strong>{text('连接你的 AI 模型（可选）', 'Connect an AI model (optional)')}</strong>
                  <p>
                    {text(
                      '当前尚未配置模型密钥，填入即可开启实时追问；也可以先跳过，进入工作台后再随时设置。',
                      'Add a model key to enable live AI coaching, or skip now and configure it later in Settings.',
                    )}
                  </p>
                </div>
                <LocalModelSetupPanel
                  compact
                  onModelReady={(ready) => {
                    setLocalModelReady((prev) => {
                      if (ready && !prev) void refresh();
                      return ready;
                    });
                  }}
                />
              </div>
            )}

            <div className="cp-ob-exp-box">
              <label className="cp-ob-section-label" htmlFor="cp-ob-exp-input">
                {isConsulting
                  ? text('粘贴一段商业案例、项目经历或个人亮点（可选）', 'Paste a case highlight or resume excerpt (optional)')
                  : text('粘贴简历片段或核心项目经历（可选）', 'Paste a resume or project highlight (optional)')}
              </label>
              <textarea
                id="cp-ob-exp-input"
                className="cp-auth-input"
                rows={4}
                value={experienceDraft}
                onChange={(e) => {
                  setExperienceDraft(e.target.value);
                  setExperienceSaved(false);
                }}
                placeholder={
                  isConsulting
                    ? text(
                        '例如：主导某消费品客户华东区渠道盈利诊断，梳理 3 类成本漏损并给出定价调整建议…',
                        'e.g. Led channel profitability turnaround for a retail client across 3 regions…',
                      )
                    : text(
                        '例如：负责高并发订单流转服务重构，将超时重试重复写入降至 0，峰值 P99 延迟压至 45ms…',
                        'e.g. Redesigned order processing pipeline, eliminating duplicate writes and cutting P99 to 45ms…',
                      )
                }
              />
              <div className="cp-ob-upload-row">
                <input
                  ref={obFileInputRef}
                  type="file"
                  hidden
                  data-testid="cp-ob-file-input"
                  accept=".pptx,.pdf,.docx,.md,.markdown,.txt"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file && !uploadingExperienceFile) void uploadExperienceFile(file, 'file');
                  }}
                />
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  data-testid="cp-ob-upload-material"
                  disabled={uploadingExperienceFile}
                  onClick={() => obFileInputRef.current?.click()}
                >
                  <Icon name="folder" size={14} />
                  <span>
                    {uploadingExperienceFile
                      ? text('正在解析…', 'Parsing…')
                      : isConsulting
                        ? text('上传简历 / 案例文稿', 'Upload resume or deck')
                        : text('上传简历 / 项目文档', 'Upload resume or doc')}
                  </span>
                </button>
                {experienceUploadStatus && (
                  <span className="cp-ob-exp-saved" role="status">
                    {experienceUploadStatus}
                  </span>
                )}
              </div>
              {experienceSaved && !experienceUploadStatus && (
                <span className="cp-ob-exp-saved">
                  {text('已记录初始经历上下文', 'Experience note recorded')}
                </span>
              )}
            </div>
          </section>
        )}

        {step === 3 && (
          <section className="cp-ob-card" data-testid="cp-ob-ready-step" aria-label={text('专属工作台就绪', 'Your workspace is ready')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text('Step 3 / 3 · 专属工作台就绪', 'Step 3 / 3 · Workspace Ready')}
              </span>
              <h2>
                {isConsulting
                  ? text('管理咨询专属工作台已就绪', 'Your Consulting Workbench is Ready')
                  : text('AI 工程专属工作台已就绪', 'Your AI Engineering Workbench is Ready')}
              </h2>
              <p>
                {text(
                  '已按你的求职方向配好题型、评分维度与面试官风格，随时可以开始第一轮练习。',
                  'Questions, rubrics, and interviewer style are tailored to your track.',
                )}
              </p>
            </div>

            <div className="cp-ob-ready-summary" data-testid="cp-ob-ready-summary">
              <div className="cp-ob-summary-chip">
                <small>{text('绑定方向', 'Career Track')}</small>
                <strong>{trackDisplayName}</strong>
              </div>
              <div className="cp-ob-summary-chip">
                <small>{text('目标岗位', 'Target Role')}</small>
                <strong>{targetRole}</strong>
              </div>
              <div className="cp-ob-summary-chip">
                <small>{text('阶段', 'Level')}</small>
                <strong>{activeSeniority ? text(activeSeniority.zh, activeSeniority.en) : targetLevel}</strong>
              </div>
            </div>

            <div className="cp-ob-pillars">
              {(isConsulting
                ? [
                    { num: '01', zh: 'MECE 案例拆解', en: 'MECE Case Drill', descZh: '假设先行拆解盈利、增长与市场进入案例', descEn: 'Hypothesis-first profitability & market entry cases' },
                    { num: '02', zh: 'Market Sizing 估算', en: 'Market Sizing', descZh: '训练自顶向下估算口径与心算核对', descEn: 'Structured top-down sizing and sanity checks' },
                    { num: '03', zh: 'PEI 行为面追问', en: 'PEI Deep Dive', descZh: '层层追问领导力、冲突化解与个人贡献', descEn: 'Deep follow-ups on leadership and impact' },
                  ]
                : [
                    { num: '01', zh: '项目深度追问', en: 'Project Deep Dive', descZh: '按真实项目架构、权衡与故障边界逐层追问', descEn: 'Probe architecture trade-offs and failure modes' },
                    { num: '02', zh: '限时测评与代码题', en: 'Timed Exam & Coding', descZh: '多题型闭卷测评，逐项定位失分原因', descEn: 'Multi-format exams with rubric evidence' },
                    { num: '03', zh: '错题精学与复测', en: 'Targeted Retest', descZh: '按薄弱项定向补齐，换新题独立验证掌握', descEn: 'Focus on missed criteria and retest cleanly' },
                  ]
              ).map((item) => (
                <article key={item.num} className="cp-ob-pillar-card">
                  <span className="cp-ob-pillar-num">{item.num}</span>
                  <h3>{text(item.zh, item.en)}</h3>
                  <p>{text(item.descZh, item.descEn)}</p>
                </article>
              ))}
            </div>

            {generatingPack && (
              <div className="cp-ob-pack-loading" role="status">
                <Icon name="sparkles" size={16} />
                <span>{text('正在后台准备首批专属练习题（无需等待，可直接进入）…', 'Preparing starter questions in the background…')}</span>
              </div>
            )}

            {!generatingPack && starterPack?.items && starterPack.items.length > 0 && (
              <div className="cp-ob-pack-list" data-testid="cp-starter-pack-items">
                {starterPack.items.slice(0, 4).map((item, idx) => {
                  const badge = FORMAT_BADGE_LABELS[item.format] ?? { zh: item.format, en: item.format };
                  return (
                    <article key={item.id || idx} className="cp-ob-pack-item">
                      <div className="cp-ob-pack-item-meta">
                        <span className="cp-ob-pack-fmt">{text(badge.zh, badge.en)}</span>
                        {item.skill_name && <span className="cp-ob-pack-skill">{item.skill_name}</span>}
                      </div>
                      <p className="cp-ob-pack-title">{item.title.replace(/\{\{blank_\d+\}\}/g, '____')}</p>
                    </article>
                  );
                })}
              </div>
            )}
          </section>
        )}
      </main>

      <footer className="cp-ob-footer is-narrow">
        {step === 1 ? (
          <span className="cp-ob-footer-hint">
            {text('只需 1 分钟，随时可在设置中重开向导。', 'Takes 1 minute · reopen anytime in Settings.')}
          </span>
        ) : (
          <button
            type="button"
            className="cp-auth-secondary-btn"
            disabled={finishing || uploadingExperienceFile}
            onClick={() => setStep((s) => (s === 3 ? 2 : 1))}
          >
            {text('← 上一步', '← Back')}
          </button>
        )}

        <div className="cp-ob-footer-actions">
          {step === 1 && (
            <button
              type="button"
              className="cp-ob-cta-btn"
              disabled={savingStep1}
              onClick={() => void handleStep1Next()}
            >
              {savingStep1
                ? text('正在保存方向…', 'Saving track…')
                : text('下一步：放一份经历或直接开练 →', 'Next: Experience or start →')}
            </button>
          )}
          {step === 2 && (
            <>
              <button
                type="button"
                className="cp-auth-secondary-btn"
                data-testid="cp-ob-skip-sample-btn"
                disabled={uploadingExperienceFile}
                onClick={() => void handleStep2Next(true)}
              >
                {text('先用示例直接开练 →', 'Skip & start with sample →')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                disabled={uploadingExperienceFile}
                onClick={() => void handleStep2Next(false)}
              >
                {uploadingExperienceFile
                  ? text('正在保存经历…', 'Saving…')
                  : experienceDraft.trim()
                    ? text('保存经历并进入下一步 →', 'Save & continue →')
                    : text('下一步：进入工作台 →', 'Next: Workspace ready →')}
              </button>
            </>
          )}
          {step === 3 && (
            <>
              <button
                type="button"
                className="cp-auth-secondary-btn"
                data-testid="cp-ob-start-exam-btn"
                disabled={finishing}
                onClick={() => void handleFinish('/exam')}
              >
                {text('先做一次摸底测评', 'Take quick baseline exam')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                data-testid="cp-ob-enter-workspace-btn"
                disabled={finishing}
                onClick={() => void handleFinish('/chat')}
              >
                {finishing
                  ? text('正在进入工作台…', 'Opening workspace…')
                  : text('进入专属工作台 →', 'Enter Workspace →')}
              </button>
            </>
          )}
        </div>
      </footer>
    </div>
  );
}
