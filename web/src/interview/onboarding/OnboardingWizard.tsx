import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  authApi,
  FALLBACK_DOMAIN_PACKS,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type DomainPackItem,
  type IndustryCategoryItem,
  type PackTrackItem,
  type SeniorityLevelItem,
  type StarterPackPayload,
} from '../../api/auth';
import { buildVerifiedPairingCommands } from '../../api/devices';
import { OsCommandTerminal } from '../../public/PublicChrome';
import { useLocale } from '../../i18n';
import { WorkspaceSessionContext } from '../auth/AuthGate';
import { BrandEmblem } from '../kit/BrandEmblem';
import { EvidenceGauge, type GaugeDomain } from '../kit/EvidenceGauge';
import { Icon } from '../kit/Icon';
import { uploadProjectMaterial } from '../kit/safeMaterialUpload';
import { useIsMobile, useMobileKeyboardOpen } from '../mobile/useMobileViewport';
import { BYOK_NOTICE } from '../settings/localByokVault';
import { LocalModelSetupPanel } from '../settings/ModelsRegistryPanel';
import { useOnboarding } from './OnboardingContext';

const HONEST_PREVIEW: ReadonlyArray<GaugeDomain> = [
  { key: 'd1', name: '核心专业', current: 4.1, target: 4.0, status: 'PASS' },
  { key: 'd2', name: '案例拆解', current: 4.0, target: 4.0, status: 'PASS' },
  { key: 'd3', name: '数据推演', current: 3.0, target: 4.0, status: 'PARTIAL' },
  { key: 'd4', name: '方案落地', current: 2.4, target: 4.0, status: 'GAP' },
  { key: 'd5', name: '风险权衡', current: null, target: 4.0, status: 'UNKNOWN' },
  { key: 'd6', name: '复盘表达', current: null, target: 4.0, status: 'UNKNOWN' },
];

const FALLBACK_INDUSTRIES: IndustryCategoryItem[] = [
  {
    key: 'tech_ai',
    zh_name: '互联网技术 / AI',
    en_name: 'Tech & AI Engineering',
    zh_desc: '后端、全栈、AI Agent、大模型应用、数据与算法研发',
    en_desc: 'Backend, Full-stack, AI Agent, LLM apps, Data & ML',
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
      { zh: 'RAG 与知识检索架构', en: 'RAG & Knowledge Retrieval' },
      { zh: 'Agent 编排与工具调用', en: 'Agent Orchestration & Tooling' },
      { zh: '核心代码实现与工程质量', en: 'Code Implementation & Quality' },
      { zh: '评估体系与线上可观测', en: 'Evaluation & Observability' },
      { zh: '生产稳定性与故障排障', en: 'Reliability & Troubleshooting' },
    ],
  },
  {
    key: 'management_consulting',
    zh_name: '管理咨询',
    en_name: 'Management Consulting',
    zh_desc: '战略与管理咨询、MECE 商业案例拆解、市场规模测算、财务经营分析与高管汇报',
    en_desc: 'Strategy & Management Consulting, MECE Case Structuring, Market Sizing & Executive Synthesis',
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
      { zh: '行业竞争格局与终局研判', en: 'Competitive Landscape & Moat' },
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
  if (available.some((ind) => ind.key === mapped)) {
    return mapped;
  }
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
  spot_bug: { zh: '情境排错', en: 'Trap & Diagnosis' },
  open: { zh: '自由问答', en: 'Open Response' },
  code: { zh: '代码设计', en: 'Code & Design' },
  case_proposal: { zh: '案例推演 / 方案', en: 'Case & Proposal' },
};

export function OnboardingWizard() {
  const mobile = useIsMobile();
  useMobileKeyboardOpen(mobile, { revealField: true });
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const session = useContext(WorkspaceSessionContext);
  const {
    state,
    refresh,
    saveProfile,
    markExperienceImported,
    initDevicePair,
    skipDevicePair,
    completeWizard,
    skipWizard,
  } = useOnboarding();

  const rawIndustries = state?.industries?.length ? state.industries : FALLBACK_INDUSTRIES;
  const supportedIndustries = rawIndustries.filter(
    (ind) => ind.key === 'tech_ai' || ind.key === 'management_consulting',
  );
  const industries = supportedIndustries.length > 0 ? supportedIndustries : FALLBACK_INDUSTRIES;
  const seniorityLevels = state?.seniority_levels?.length ? state.seniority_levels : FALLBACK_SENIORITY;

  const [step, setStep] = useState<1 | 2 | 3 | 4 | 5>(1);
  const currentStep = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const main = currentStep.current;
    main?.focus({ preventScroll: true });
    main?.parentElement?.scrollIntoView({ block: 'start', behavior: 'instant' });
  }, [step]);
  const [packCatalog, setPackCatalog] = useState<DomainPackItem[]>(() => [...FALLBACK_DOMAIN_PACKS]);
  const [selectedTrackId, setSelectedTrackId] = useState<string>('ai_agent');
  const [experienceDraft, setExperienceDraft] = useState('');
  const [experienceSaved, setExperienceSaved] = useState(false);
  const [savedExperienceDraft, setSavedExperienceDraft] = useState<string | null>(null);
  const [experienceUploadStatus, setExperienceUploadStatus] = useState<string | null>(null);
  const [uploadingExperienceFile, setUploadingExperienceFile] = useState(false);
  const obFileInputRef = useRef<HTMLInputElement | null>(null);
  const [pairingLoading, setPairingLoading] = useState(false);
  const [pairingFailure, setPairingFailure] = useState(false);
  const pairing = state?.onboarding?.pairing;
  const commands = pairing?.server_url && /^\d{6}$/.test(pairing.pairing_code)
    ? buildVerifiedPairingCommands(pairing)
    : null;
  const [industryKey, setIndustryKey] = useState<string>('tech_ai');
  const [targetRole, setTargetRole] = useState('AI Agent 应用开发工程师');
  const [targetLevel, setTargetLevel] = useState('senior_3_5');
  const [customLevelLabel, setCustomLevelLabel] = useState('');
  const [jdExcerpt, setJdExcerpt] = useState('');
  const [showJdBox, setShowJdBox] = useState(false);
  const [focusDomains, setFocusDomains] = useState<string[]>([
    '系统架构与高并发设计',
    'RAG 与知识检索架构',
    'Agent 编排与工具调用',
  ]);
  const [customDirectionInput, setCustomDirectionInput] = useState('');
  const [savingStep2, setSavingStep2] = useState(false);
  const profileTouchedRef = useRef(false);
  const hydratedWorkspaceIdRef = useRef<number | null>(null);

  // Step 4 Starter Pack ceremony state
  const [starterPack, setStarterPack] = useState<StarterPackPayload | null>(null);
  const [generatingPack, setGeneratingPack] = useState(false);
  const [packError, setPackError] = useState<string | null>(null);
  const [finishing, setFinishing] = useState(false);
  const [progressFailed, setProgressFailed] = useState(false);

  useEffect(() => {
    let mounted = true;
    void fetchDomainPacksCatalog().then((res) => {
      if (mounted && res.packs.length > 0) {
        setPackCatalog(res.packs);
      }
    });
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    if (!state) return;
    const wsId = state.workspace?.id ?? null;
    if (wsId !== hydratedWorkspaceIdRef.current) {
      const switchedWorkspace = hydratedWorkspaceIdRef.current !== null;
      hydratedWorkspaceIdRef.current = wsId;
      if (switchedWorkspace) {
        profileTouchedRef.current = false;
      }
    }
    if (!profileTouchedRef.current) {
      if (state.workspace?.industry_key) {
        const norm = normalizeIndustryKey(state.workspace.industry_key, industries);
        setIndustryKey(norm);
        const matchedPack = resolveActivePack(packCatalog, {
          packId: state.workspace.pack_id,
          industryKey: norm,
          showRepoConnector: state.workspace.show_repo_connector,
        });
        if (matchedPack.tracks.length > 0) {
          setSelectedTrackId((prev) =>
            matchedPack.tracks.some((t) => t.id === prev) ? prev : matchedPack.tracks[0].id,
          );
        }
      }
      if (state.workspace?.target_role) setTargetRole(state.workspace.target_role);
      if (state.workspace?.target_level) {
        const lvl = state.workspace.target_level;
        const mapped =
          lvl === 'P5'
            ? 'junior_1_3'
            : lvl === 'P6'
              ? 'senior_3_5'
              : lvl === 'P7'
                ? 'staff_5_plus'
                : lvl === 'P8'
                  ? 'lead_mgmt'
                  : lvl;
        setTargetLevel(mapped);
      }
      if (state.onboarding.custom_level_label) setCustomLevelLabel(state.onboarding.custom_level_label);
      if (state.onboarding.jd_excerpt) {
        setJdExcerpt(state.onboarding.jd_excerpt);
        setShowJdBox(true);
      }
      if (state.onboarding.focus_domains.length > 0) {
        setFocusDomains(state.onboarding.focus_domains);
      }
    }
  }, [state]); // eslint-disable-line react-hooks/exhaustive-deps

  const activeIndustry = industries.find((ind) => ind.key === industryKey) ?? industries[0];
  const activePack = resolveActivePack(packCatalog, {
    industryKey,
    showRepoConnector: activeIndustry.show_repo_connector,
  });
  const repoScanEnabled = activePack.ui_capabilities.repo_scan !== false;
  const legacyPack = activePack.id !== 'ai-engineering';
  const deviceAlreadyPaired = Boolean(state?.onboarding?.device_paired);
  const showDeviceStep = repoScanEnabled && !deviceAlreadyPaired;
  const totalSteps = showDeviceStep ? 5 : 4;

  function handleSelectIndustry(ind: IndustryCategoryItem) {
    profileTouchedRef.current = true;
    if (industryKey !== ind.key) {
      setStarterPack(null);
      setPackError(null);
    }
    setIndustryKey(ind.key);
    const packForInd = resolveActivePack(packCatalog, { industryKey: ind.key });
    if (packForInd.tracks.length > 0) {
      setSelectedTrackId(packForInd.tracks[0].id);
    }
    const defaultRole = english ? ind.role_suggestions[0]?.en : ind.role_suggestions[0]?.zh;
    if (defaultRole) setTargetRole(defaultRole);
    const defaultDirs = ind.focus_directions
      .slice(0, 3)
      .map((d) => (english ? d.en : d.zh));
    setFocusDomains(defaultDirs);
  }

  function handleSelectTrack(track: PackTrackItem) {
    profileTouchedRef.current = true;
    setSelectedTrackId(track.id);
    const roleLabel = english
      ? track.en_name || track.name
      : track.zh_name || track.name;
    if (roleLabel) {
      setTargetRole(roleLabel);
    }
    if (track.focus_directions && track.focus_directions.length > 0) {
      setFocusDomains(track.focus_directions.slice(0, 4));
    }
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

  async function handleStep2Next() {
    if (legacyPack) {
      setStep(3); // Preserve historical profile without rewriting a frozen industry.
      return;
    }
    setSavingStep2(true);
    setProgressFailed(false);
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
        industry_key: normalizeIndustryKey(industryKey, industries),
        target_role: targetRole.trim() || fallbackRole,
        target_level: targetLevel || 'senior_3_5',
        custom_level_label: customLevelLabel.trim() || null,
        jd_excerpt: jdExcerpt.trim() || null,
        focus_domains: effectiveDomains,
      });
      setStep(3);
    } catch {
      setProgressFailed(true);
    } finally {
      setSavingStep2(false);
    }
  }

  const [localModelReady, setLocalModelReady] = useState(false);
  const llmConfigured = Boolean(
    localModelReady ||
      state?.llm?.configured ||
      (state?.llm as { ready?: boolean } | undefined)?.ready,
  );

  const canGeneratePack = !legacyPack && llmConfigured;
  const generationFailure = text(
    '生成题目时遇到问题，可重试或直接进入工作台。',
    'Could not generate questions. Retry or continue to your workspace.',
  );
  const readFailure = text(
    '未能读取已有题目。可返回上一步后重试，或稍后到题库查看。',
    'Could not load existing questions. Go back to retry or check the question bank later.',
  );
  const triggerStarterPackGeneration = useCallback(async (force = false) => {
    if (!canGeneratePack || generatingPack) return;
    setGeneratingPack(true);
    setPackError(null);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force });
      setStarterPack(res);
    } catch (err) {
      setPackError(err instanceof Error ? err.message : generationFailure);
    } finally {
      setGeneratingPack(false);
    }
  }, [canGeneratePack, generatingPack, generationFailure]);

  useEffect(() => {
    if (step !== 4 || !legacyPack || starterPack) return;
    let active = true;
    setPackError(null);
    void authApi.starterPack().then(
      (pack) => { if (active) setStarterPack(pack); },
      () => { if (active) setPackError(readFailure); },
    );
    return () => { active = false; };
  }, [step, legacyPack, starterPack, readFailure]);

  useEffect(() => {
    // Recheck a missing model only after revisiting setup. Keep completed batches.
    if (step === 3 && starterPack?.status === 'llm_unconfigured') setStarterPack(null);
    if (step === 4 && canGeneratePack && !starterPack && !generatingPack && !packError) {
      void triggerStarterPackGeneration(false);
    }
  }, [step, canGeneratePack, starterPack, generatingPack, packError, triggerStarterPackGeneration]);

  const waitingForModel = !legacyPack && starterPack?.status !== 'ready' &&
    (!llmConfigured || starterPack?.status === 'llm_unconfigured');

  function packHeading() {
    if (generatingPack) return text('正在生成岗位母题…', 'Generating starter questions…');
    if (packError && !legacyPack) return text('本次生成未完成', 'Generation incomplete');
    if (starterPack?.status === 'ready') {
      const count = starterPack.generated_count;
      return starterPack.cached || legacyPack
        ? text(`题库已有 ${count} 道岗位母题`, `${count} starter questions already in your bank`)
        : text(`已生成 ${count} 道岗位母题`, `${count} starter questions ready`);
    }
    return waitingForModel
      ? text('本次未生成岗位母题', 'No new questions generated')
      : text('岗位母题', 'Starter questions');
  }

  async function uploadExperienceFile(file: File, source: 'file' | 'paste' = 'file', pastedText?: string): Promise<boolean> {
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
        text('已解析并保存经历材料，已关联到备战档案。', 'Experience material parsed and saved to your dossier.'),
      );
      return true;
    } catch (err) {
      setExperienceUploadStatus(err instanceof Error ? err.message : text('未能确认资料保存，请重试。', 'Could not confirm material persistence. Please retry.'));
      return false;
    } finally {
      setUploadingExperienceFile(false);
      if (obFileInputRef.current) obFileInputRef.current.value = '';
    }
  }

  async function handleStep4FilePick(files: FileList | null) {
    const file = files?.[0];
    if (!file || uploadingExperienceFile) return;
    await uploadExperienceFile(file, 'file');
  }

  async function handleStep4Next(skipExperience = false) {
    if (uploadingExperienceFile) return;
    if (!skipExperience && experienceDraft.trim() && experienceDraft !== savedExperienceDraft) {
      const pasted = experienceDraft.trim();
      const saved = await uploadExperienceFile(
        new File([pasted], 'experience-notes.txt', { type: 'text/plain;charset=utf-8' }),
        'paste',
        pasted,
      );
      if (saved) await advanceAfterExperience();
      return;
    }
    await advanceAfterExperience();
  }

  async function advanceAfterExperience() {
    if (!showDeviceStep) {
      if (!repoScanEnabled) {
        try {
          await skipDevicePair();
        } catch {
          /* non-blocking */
        }
      }
      await handleFinish('/exam');
      return;
    }
    setStep(5);
    await handleRefreshPairingCode();
  }

  async function handleRefreshPairingCode() {
    setPairingLoading(true);
    setPairingFailure(false);
    try {
      await initDevicePair();
    } catch {
      setPairingFailure(true);
    } finally {
      setPairingLoading(false);
    }
  }

  async function handleFinish(destination?: string, skip = false) {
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

  const llmSourceLabel =
    state?.llm?.source === 'shared'
      ? text(
          `来源：服务端默认模型（${state.llm?.model || state.llm?.provider}）`,
          `Source: Server default (${state.llm?.model || state.llm?.provider})`,
        )
      : state?.llm?.source === 'edge_daemon'
        ? text(
            `来源：本机守护进程 Keychain（${state.llm?.model || state.llm?.provider}）`,
            `Source: Local daemon Keychain (${state.llm?.model || state.llm?.provider})`,
          )
        : text(
            `来源：本机模型配置（${state?.llm?.model || state?.llm?.provider || '已就绪'}）`,
            `Source: Local model (${state?.llm?.model || state?.llm?.provider || 'ready'})`,
          );

  const candidateDirections = activeIndustry.focus_directions.map((d) =>
    english ? d.en : d.zh,
  );
  const customOnlyDirections = focusDomains.filter((d) => !candidateDirections.includes(d));

  return (
    <div className="cp-ob-page" data-testid="cp-onboarding-wizard">
      <header className="cp-ob-topbar">
        <div className="cp-ob-brand">
          <BrandEmblem size={30} />
          <span>InterviewBuddy</span>
        </div>

        <nav className="cp-ob-stepper" aria-label={text('新手向导步骤', 'Onboarding steps')}>
          {[
            { n: 1 as const, zh: '账号与闭环', en: 'Account & Loop' },
            { n: 2 as const, zh: '行业与方向', en: 'Industry & Role' },
            { n: 3 as const, zh: '模型设置', en: 'Model Setup' },
            { n: 4 as const, zh: '导入经历', en: 'Experience & Pack' },
            ...(showDeviceStep ? [{ n: 5 as const, zh: '连接电脑', en: 'Connect PC' }] : []),
          ].map((item) => (
            <button
              key={item.n}
              type="button"
              className={`cp-ob-step-pill${step === item.n ? ' is-active' : step > item.n ? ' is-done' : ''}`}
              aria-current={step === item.n ? 'step' : undefined}
              disabled={item.n >= step || savingStep2 || finishing || uploadingExperienceFile || pairingLoading}
              onClick={() => setStep(item.n)}
            >
              <span className="cp-ob-step-num">{step > item.n ? '✓' : item.n}</span>
              <span>{text(item.zh, item.en)}</span>
            </button>
          ))}
        </nav>

        <button type="button" className="cp-ob-skip-btn" disabled={finishing || savingStep2 || uploadingExperienceFile || pairingLoading}
          onClick={() => void handleFinish(undefined, true)}>
          {text('跳过向导 →', 'Skip wizard →')}
        </button>
      </header>

      <main
        className="cp-ob-main"
        ref={currentStep}
        tabIndex={-1}
        onFocus={({ target }) => {
          if (mobile && target.matches('input:not([type="file"]), textarea')) {
            target.scrollIntoView({ block: 'nearest', behavior: 'instant' });
          }
        }}
      >
        {progressFailed && (
          <p role="alert">{text('未能保存向导进度，请检查连接后重试。', 'Could not save setup progress. Check your connection and retry.')}</p>
        )}
        {step === 1 && (
          <>
            <span className="cp-ob-step-tag">
              {text(`实证备战向导 · Step 1 / ${totalSteps}`, `Evidence-Driven Setup · Step 1 / ${totalSteps}`)}
            </span>
            <div className="cp-ob-account-strip" data-testid="cp-ob-account-strip">
              <span>
                {session.account
                  ? text(
                      `当前账号：${session.account.display_name || session.account.username} · 个人独立档案`,
                      `Account: ${session.account.display_name || session.account.username} · Private profile`,
                    )
                  : session.requireAccount
                    ? text(
                        '云端账号已就绪 · 登录后自动保存个人诊断档案与实证记录',
                        'Cloud account ready · Sign in to persist your private evidence & progress',
                      )
                    : text(
                        '本地自部署模式 · 无需注册即可保存个人数据，直接继续',
                        'Self-hosted local mode · No registration required, continue directly',
                      )}
              </span>
            </div>
            <div className="cp-ob-hero">
              <h1>
                {text(
                  '欢迎来到 InterviewBuddy',
                  'Welcome to InterviewBuddy',
                )}
              </h1>
              <p>
                {text(
                  '当前可新建 AI 工程岗位练习，已有的咨询资料仍可查看。只有独立作答才能证明掌握程度。',
                  'New practice is available for AI engineering. You can still read past consulting materials. Mastery requires independent answers.',
                )}
              </p>
            </div>

            <div className="cp-ob-pillars">
              <article className="cp-ob-pillar-card">
                <div className="cp-ob-pillar-top">
                  <span className="cp-ob-pillar-num">01</span>
                  <span className="cp-auth-loop-tag is-score">{text('独立评分', 'Rubric Evidence')}</span>
                </div>
                <h2>{text('真实作答诊断', 'Real-Answer Diagnosis')}</h2>
                <p>
                  {text(
                    '从一道题开始。提交后，已评分的题目会显示原答和评分依据。',
                    'Start with one question. Once scored, you can review your answer and the grading evidence.',
                  )}
                </p>
              </article>

              <article className="cp-ob-pillar-card">
                <div className="cp-ob-pillar-top">
                  <span className="cp-ob-pillar-num">02</span>
                  <span className="cp-auth-loop-tag is-partial">{text('靶向深学', 'Visual Study')}</span>
                </div>
                <h2>{text('按失分项精学', 'Targeted Gap Study')}</h2>
                <p>
                  {text(
                    '对照原答找出遗漏的要点，带着具体问题继续学习。',
                    'Compare your answer with the missed criteria and focus your next study session on those gaps.',
                  )}
                </p>
              </article>

              <article className="cp-ob-pillar-card">
                <div className="cp-ob-pillar-top">
                  <span className="cp-ob-pillar-num">03</span>
                  <span className="cp-auth-loop-tag is-pass">{text('同域新题验证', 'Fresh Retest')}</span>
                </div>
                <h2>{text('同域新题复测', 'Fresh Domain Retest')}</h2>
                <p>
                  {text(
                    '学完后，独立回答考查同一能力的新题，检查自己能否补上原来的失分点。',
                    'Try a new question on the same skill without help and check whether you covered what you missed.',
                  )}
                </p>
              </article>
            </div>

            <div className="cp-ob-honest-strip">
              <EvidenceGauge domains={HONEST_PREVIEW} size={104} subtitle="" unknownLabel="" />
              <div className="cp-ob-honest-copy">
                <div className="cp-ob-honest-title">
                  <span>
                    {text(
                      '以下为示例。没有独立作答证据时显示待评估。',
                      'Example only. Unassessed areas need an independent answer.',
                    )}
                  </span>
                  <span className="cp-auth-unknown-pill">{text('待评估', 'Unassessed')}</span>
                </div>
                <p>
                  {text(
                    '你的作答和个人材料仅保存在个人账号下，默认隔离保护。',
                    'Your answers and personal materials stay strictly isolated under your account.',
                  )}
                </p>
              </div>
            </div>
          </>
        )}

        {step === 2 && (
          <section className="cp-ob-card" aria-label={text('选择行业、目标岗位与学习方向', 'Select industry, target role & learning directions')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text(`Step 2 / ${totalSteps} · 行业与目标方向`, `Step 2 / ${totalSteps} · Track & Focus`)}
              </span>
              <h2>{text('选择岗位和练习方向', 'Choose a role and focus')}</h2>
              <p>
                {text(
                  '之后可以在设置里修改。',
                  'You can change these choices in settings.',
                )}
              </p>
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('1. 选择行业', '1. Industry')}</span>
              <div className="cp-ob-industry-grid" role="radiogroup" aria-label={text('行业赛道', 'Industry sector')}>
                {industries.filter((ind) => ind.key === "tech_ai" || ind.key === industryKey).map((ind) => {
                  const active = ind.key === industryKey;
                  return (
                    <button
                      key={ind.key}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      data-testid={`cp-industry-${ind.key}`}
                      className={`cp-ob-industry-card${active ? ' is-active' : ''}`}
                      disabled={ind.key !== "tech_ai"}
                      title={ind.key !== "tech_ai" ? text("历史行业（新建已冻结）", "Historical industry (creation frozen)") : undefined}
                      onClick={() => handleSelectIndustry(ind)}
                    >
                      <div className="cp-ob-industry-top">
                        <strong>{english ? ind.en_name : ind.zh_name}</strong>
                        <span className="cp-ob-industry-fmt">
                          {ind.default_practical_format === 'code'
                            ? text('代码实战', 'Code')
                            : text('案例推演', 'Case')}
                        </span>
                      </div>
                      <small>{english ? ind.en_desc : ind.zh_desc}</small>
                    </button>
                  );
                })}
              </div>
              {activePack.id !== 'ai-engineering' && (
                <div
                  className="cp-ob-prefill-banner"
                  data-testid="legacy-consulting-boundary-notice"
                  role="status"
                  style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}
                >
                  <span>
                    {text(
                      '当前为历史管理咨询空间：历史记录与报告保持只读可查并支持导出，不再开放新建咨询练习。如需新建练习，可切换至 AI 工程主线。',
                      'This workspace uses the legacy Management Consulting track: historical records remain readable and exportable, while new consulting creation is frozen. Switch to AI Engineering to start new practice.',
                    )}
                  </span>
                  {industries.some((ind) => ind.key === 'tech_ai') && (
                    <button
                      type="button"
                      className="cp-auth-secondary-btn"
                      data-testid="switch-legacy-to-ai-engineering-btn"
                      onClick={() => {
                        const aiInd = industries.find((ind) => ind.key === 'tech_ai');
                        if (aiInd) handleSelectIndustry(aiInd);
                      }}
                    >
                      {text('切换至 AI 工程主线 →', 'Switch to AI Engineering →')}
                    </button>
                  )}
                </div>
              )}
              {activePack.tracks.length > 0 && (
                <div className="cp-ob-track-row" role="radiogroup" aria-label={text('细分方向', 'Career track')}>
                  <span className="cp-ob-section-label">
                    {text('细分方向', 'Career track')}
                  </span>
                  <div className="cp-ob-chip-row">
                    {activePack.tracks.map((track) => {
                      const active = track.id === selectedTrackId;
                      return (
                        <button
                          key={track.id}
                          type="button"
                          role="radio"
                          aria-checked={active}
                          data-testid={`cp-track-${track.id}`}
                          className={`cp-ob-chip${active ? ' is-active' : ''}`}
                          onClick={() => handleSelectTrack(track)}
                        >
                          {english ? track.en_name || track.name : track.name}
                        </button>
                      );
                    })}
                  </div>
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
                  activePack.id === 'ai-engineering'
                    ? text('输入具体目标岗位，如 AI Agent 工程师', 'e.g. AI Agent Engineer')
                    : text('输入具体目标岗位（当前为历史管理咨询空间）', 'Target role (legacy Management Consulting workspace)')
                }
              />
              <button
                type="button"
                className="cp-auth-link-btn"
                style={{ alignSelf: 'flex-start' }}
                onClick={() => setShowJdBox((v) => !v)}
              >
                {showJdBox
                  ? text('收起岗位 JD 摘要 ▴', 'Hide JD excerpt ▴')
                  : text('+ 添加岗位要求（可选）▾', '+ Add role requirements (optional) ▾')}
              </button>
              {showJdBox && (
                <textarea
                  rows={3}
                  maxLength={4000}
                  className="cp-auth-input"
                  aria-label={text('目标岗位 JD 摘要', 'Target JD excerpt')}
                  value={jdExcerpt}
                  onChange={(e) => setJdExcerpt(e.target.value)}
                  placeholder={text('粘贴目标岗位职责与任职要求摘要…', 'Paste key responsibilities and qualifications…')}
                />
              )}
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('3. 工作年限与职级', '3. Experience level')}</span>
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
              <input
                type="text"
                maxLength={48}
                aria-label={text('可选内部职级标签', 'Optional custom level label')}
                className="cp-auth-input"
                value={customLevelLabel}
                onChange={(e) => setCustomLevelLabel(e.target.value)}
                placeholder={text('可选：补充企业/体系职级名（如 P6 / L5 / Senior Associate / Consultant）', 'Optional custom level badge (e.g. L5 / Senior Associate / Consultant)')}
              />
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">
                {text('4. 练习方向（可多选或自定义）', '4. Choose or add practice topics')}
              </span>
              <div className="cp-ob-domain-grid">
                {candidateDirections.map((label) => {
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
                {customOnlyDirections.map((label) => (
                  <button
                    key={label}
                    type="button"
                    className="cp-ob-domain-card is-selected"
                    aria-pressed={true}
                    onClick={() => toggleDomain(label)}
                  >
                    <span className="cp-ob-domain-check" aria-hidden="true">
                      <Icon name="check" size={11} />
                    </span>
                    <span>{label}</span>
                  </button>
                ))}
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
                    activePack.id === 'ai-engineering'
                      ? text('输入专题，如 RAG 召回评测', 'Add a topic, e.g. RAG evaluation')
                      : text('输入细分学习专题回车添加', 'Type a custom topic and press Enter')
                  }
                />
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  onClick={handleAddCustomDirection}
                >
                  {text('+ 添加方向', '+ Add topic')}
                </button>
              </div>
            </div>
          </section>
        )}

        {step === 3 && (
          <section className="cp-ob-card" aria-label={text('AI 模型就绪配置', 'AI model readiness')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text(`Step 3 / ${totalSteps} · 模型设置（可跳过）`, `Step 3 / ${totalSteps} · Model Setup (Skippable)`)}
              </span>
              <h2>
                {llmConfigured
                  ? text('AI 模型已就绪', 'AI model ready')
                  : text('连接你的 AI 模型', 'Connect your AI model')}
              </h2>
              <p>
                {text(BYOK_NOTICE.zh, BYOK_NOTICE.en)}
              </p>
            </div>

            {llmConfigured && llmSourceLabel ? (
              <div className="cp-ob-ready-banner" role="status">
                <span className="cp-ob-ready-icon">
                  <Icon name="shield-check" size={14} />
                </span>
                <div className="cp-ob-ready-copy">
                  <strong>
                    {text(
                      'AI 模型已接通 · 支持按所选行业与岗位实时定制专属母题包、模拟追问与逐项判分',
                      'Model connected · Ready for tailored starter pack generation, live exams & coaching',
                    )}
                  </strong>
                  <span>{llmSourceLabel}</span>
                </div>
              </div>
            ) : null}

            <LocalModelSetupPanel
              compact
              onModelReady={(ready) => {
                setLocalModelReady((prev) => {
                  if (ready && !prev) void refresh();
                  return ready;
                });
              }}
            />
          </section>
        )}

        {step === 4 && (
          <section className="cp-ob-card" data-testid="cp-starter-pack-step" aria-label={text('导入经历与专属母题包', 'Import experience & starter pack')}>
            <div className="cp-ob-card-head">
              <div className="cp-ob-pack-summary-pills">
                <span className="cp-ob-step-tag">
                  {text(`Step 4 / ${totalSteps} · 导入经历（可跳过）`, `Step 4 / ${totalSteps} · Import Experience (Skippable)`)}
                </span>
                <span className="cp-ob-step-tag">
                  {english ? activeIndustry.en_name : activeIndustry.zh_name}
                </span>
                <span className="cp-auth-unknown-pill">{targetRole}</span>
              </div>
              <h2>{packHeading()}</h2>
              {!generatingPack && !packError && (legacyPack || waitingForModel) && (
                <p role="status">
                  {waitingForModel
                    ? text('未连接可用模型。可返回上一步连接，也可稍后在题库生成。', 'No model connected. Go back to connect one, or generate questions later from the bank.')
                    : text('此行业已停止新建练习，仍可查看已有题目。', 'New practice is disabled for this industry. You can still review existing questions.')}
                </p>
              )}
            </div>

            {generatingPack && (
              <div className="cp-ob-pack-loading" role="status">
                <Icon name="sparkles" size={18} />
                <span>
                  {text(
                    `正在为「${focusDomains.slice(0, 3).join(' · ')}」准备题目和评分标准…`,
                    `Authoring multi-format questions & rubrics for "${focusDomains.slice(0, 3).join(' · ')}"…`,
                  )}
                </span>
              </div>
            )}

            {packError && (
              <div className="cp-auth-alert" role="alert">
                <span>{packError}</span>
                {canGeneratePack && (
                  <button
                    type="button"
                    className="cp-auth-secondary-btn"
                    onClick={() => void triggerStarterPackGeneration(starterPack?.status === 'ready')}
                  >
                    {text('重试生成', 'Retry generation')}
                  </button>
                )}
              </div>
            )}

            {!generatingPack && starterPack?.items && starterPack.items.length > 0 && (
              <div className="cp-ob-pack-list" data-testid="cp-starter-pack-items">
                {starterPack.items.map((item, idx) => {
                  const badge = FORMAT_BADGE_LABELS[item.format] ?? { zh: item.format, en: item.format };
                  return (
                    <article key={item.id || idx} className="cp-ob-pack-item">
                      <div className="cp-ob-pack-item-meta">
                        <span className="cp-ob-pack-fmt">{text(badge.zh, badge.en)}</span>
                        {item.skill_name && <span className="cp-ob-pack-skill">{item.skill_name}</span>}
                        <span className="cp-ob-pack-diff">L{item.difficulty}</span>
                      </div>
                      <p className="cp-ob-pack-title">{item.title}</p>
                    </article>
                  );
                })}
              </div>
            )}

            <div className="cp-ob-exp-box">
              <label className="cp-ob-section-label" htmlFor="cp-ob-exp-input">
                {repoScanEnabled
                  ? text('简历、项目摘要或仓库说明（可选）', 'Resume, project or repo notes (optional)')
                  : text('粘贴 Case 经历摘要或直接上传 PPTX / PDF 报告', 'Paste case highlights or upload PPTX / PDF deck')}
              </label>
              <textarea
                id="cp-ob-exp-input"
                className="cp-auth-input"
                rows={3}
                value={experienceDraft}
                onChange={(e) => { setExperienceDraft(e.target.value); setExperienceSaved(false); }}
                placeholder={
                  repoScanEnabled
                    ? text(
                        '粘贴你负责的内容和验证结果…',
                        'Paste your contribution and how you verified it…',
                      )
                    : text(
                        '例如：主导某头部零售客户渠道盈利诊断与定价策略（已隐去客户实名）……',
                        'e.g., Led channel profitability & pricing turnaround for Client A...',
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
                  onChange={(e) => void handleStep4FilePick(e.target.files)}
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
                      : text('上传简历 / 项目材料', 'Upload resume or deck')}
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

            {!generatingPack && !packError && canGeneratePack && starterPack?.status === 'ready' && (
              <div className="cp-ob-pack-actions">
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  onClick={() => void triggerStarterPackGeneration(true)}
                >
                  <Icon name="sparkles" size={14} />
                  <span>{text('按当前方向再生成一批', 'Generate another batch')}</span>
                </button>
              </div>
            )}
          </section>
        )}

        {step === 5 && (
          <section className="cp-ob-card" data-testid="cp-ob-device-step" aria-label={text('可选连接本地电脑', 'Optional local device pairing')}>
            <div className="cp-ob-card-head">
              <span className="cp-ob-step-tag">
                {text('Step 5 / 5 · 可选连接电脑（可跳过）', 'Step 5 / 5 · Connect Computer (Optional)')}
              </span>
              <h2>{text('连接本地电脑（可选）', 'Optionally connect your local computer')}</h2>
              <p>
                {text(
                  '在自己的电脑上运行下方命令。配对码仅可使用一次，过期后请刷新。配对不会授权上传源码或同步模型密钥。也可以跳过，直接开始练习。',
                  'Code runs only on your paired local machine. Run the CLI command below with the 6-digit pairing code, or skip straight to your first diagnosis.',
                )}
              </p>
            </div>

            <div className="cp-ob-pairing-box">
              <div className="cp-ob-pairing-code-row">
                <span className="cp-ob-section-label">{text('6 位一次性配对码', '6-digit pairing code')}</span>
                <strong className="cp-ob-pairing-code" data-testid="cp-ob-pairing-code">
                  {pairingLoading ? '......' : pairingFailure ? '------' : pairing?.pairing_code || '------'}
                </strong>
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  disabled={pairingLoading}
                  onClick={() => void handleRefreshPairingCode()}
                >
                  {text('刷新配对码', 'Refresh code')}
                </button>
              </div>
              {!pairingLoading && (commands && !pairingFailure ? (
                <OsCommandTerminal testIdPrefix="onboarding-device" {...commands} />
              ) : (
                <p role="alert">{text('未取得有效配对码，请刷新或跳过连接。', 'Could not get a pairing code. Refresh or skip this step.')}</p>
              ))}
            </div>
          </section>
        )}
      </main>

      <footer className={`cp-ob-footer${step > 1 ? ' is-narrow' : ''}`}>
        {step === 1 ? (
          <span className="cp-ob-footer-hint">
            {mobile
              ? text('可跳过，稍后在设置的「外观」页重开。', 'Reopen anytime from Settings → Look.')
              : text('可跳过，稍后在设置的「界面与偏好」页重开。', 'Reopen anytime from Settings → Appearance & Preferences.')}
          </span>
        ) : (
          <button
            type="button"
            className="cp-auth-secondary-btn"
            onClick={() => setStep((s) => (s === 5 ? 4 : s === 4 ? 3 : s === 3 ? 2 : 1))}
          >
            {text('← 上一步', '← Back')}
          </button>
        )}

        <div className="cp-ob-footer-actions">
          {step === 1 && (
            <button type="button" className="cp-ob-cta-btn" onClick={() => setStep(2)}>
              {text('下一步：选择行业、岗位与学习方向 →', 'Next: Industry, role & focus →')}
            </button>
          )}
          {step === 2 && (
            <button
              type="button"
              className="cp-ob-cta-btn"
              disabled={savingStep2}
              onClick={() => void handleStep2Next()}
            >
              {savingStep2 ? text('正在保存能力树…', 'Saving profile…') : text('保存并检查 AI 模型就绪 →', 'Save & check AI model →')}
            </button>
          )}
          {step === 3 && (
            <>
              <button
                type="button"
                className="cp-auth-secondary-btn"
                onClick={() => setStep(4)}
              >
                {text('跳过模型设置', 'Skip model setup')}
              </button>
              <button type="button" className="cp-ob-cta-btn" onClick={() => setStep(4)}>
                {text('下一步：导入经历与专属母题 →', 'Next: Experience & starter pack →')}
              </button>
            </>
          )}
          {step === 4 && (
            <>
              <button
                type="button"
                className="cp-auth-secondary-btn"
                disabled={generatingPack || finishing || uploadingExperienceFile}
                onClick={() => void handleStep4Next(true)}
              >
                {showDeviceStep
                  ? text('跳过导入，进入连接设备', 'Skip import →')
                  : text('跳过导入，直接开启首次诊断', 'Skip & start diagnosis')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                disabled={generatingPack || finishing || uploadingExperienceFile}
                onClick={() => void handleStep4Next(false)}
              >
                {showDeviceStep
                  ? text('下一步：可选连接电脑 →', 'Next: Optional device setup →')
                  : finishing
                    ? text('正在进入首次诊断…', 'Launching diagnosis…')
                    : text('完成并开启首次诊断 →', 'Finish & start diagnosis →')}
              </button>
            </>
          )}
          {step === 5 && (
            <>
              <button
                type="button"
                className="cp-auth-secondary-btn"
                disabled={finishing}
                onClick={() =>
                  void (async () => {
                    try {
                      await skipDevicePair();
                    } catch {
                      /* non-blocking */
                    }
                    await handleFinish('/exam');
                  })()
                }
              >
                {text('跳过连接，直接开启首次诊断', 'Skip & launch first diagnosis')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                disabled={finishing}
                onClick={() => void handleFinish('/exam')}
              >
                {finishing
                  ? text('正在进入首次诊断…', 'Launching diagnosis…')
                  : text('完成并开启首次诊断 →', 'Finish & start diagnosis →')}
              </button>
            </>
          )}
        </div>
      </footer>
    </div>
  );
}

export default OnboardingWizard;
