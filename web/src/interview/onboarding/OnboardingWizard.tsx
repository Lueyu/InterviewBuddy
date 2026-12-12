import { useContext, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  authApi,
  FALLBACK_DOMAIN_PACKS,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type DomainPackItem,
  type IndustryCategoryItem,
  type LlmPresetItem,
  type PackTrackItem,
  type SeniorityLevelItem,
  type StarterPackPayload,
} from '../../api/auth';
import { api } from '../../api/client';
import { buildVerifiedPairingCommands } from '../../api/devices';
import { OsCommandTerminal } from '../../public/PublicChrome';
import { useLocale } from '../../i18n';
import {
  isPlainTextUploadFile,
} from '../../lib/privacyRedactor';
import { WorkspaceSessionContext } from '../auth/AuthGate';
import { BrandEmblem } from '../kit/BrandEmblem';
import { EvidenceGauge, type GaugeDomain } from '../kit/EvidenceGauge';
import { Icon } from '../kit/Icon';
import { PrivacyRedactionModal } from '../kit/PrivacyRedactionModal';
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

const FALLBACK_PRESETS: LlmPresetItem[] = [
  { id: 'deepseek', label: 'DeepSeek', provider: 'deepseek', base_url: 'https://api.deepseek.com/v1', default_model: 'deepseek-chat', models: [] },
  { id: 'openai', label: 'OpenAI', provider: 'openai', base_url: 'https://api.openai.com/v1', default_model: 'gpt-4o-mini', models: [] },
  { id: 'anthropic', label: 'Anthropic', provider: 'anthropic', base_url: 'https://api.anthropic.com/v1', default_model: 'claude-3-5-sonnet-latest', models: [] },
  { id: 'gemini', label: 'Gemini', provider: 'gemini', base_url: 'https://generativelanguage.googleapis.com/v1beta/openai', default_model: 'gemini-2.5-flash', models: [] },
  { id: 'custom', label: 'OpenAI 兼容', provider: 'openai', base_url: '', default_model: '', models: [], custom: true },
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
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();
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
  const [packCatalog, setPackCatalog] = useState<DomainPackItem[]>(() => [...FALLBACK_DOMAIN_PACKS]);
  const [selectedTrackId, setSelectedTrackId] = useState<string>('ai_agent');
  const [experienceDraft, setExperienceDraft] = useState('');
  const [experienceSaved, setExperienceSaved] = useState(false);
  const [savedExperienceDraft, setSavedExperienceDraft] = useState<string | null>(null);
  const [experienceUploadStatus, setExperienceUploadStatus] = useState<string | null>(null);
  const [uploadingExperienceFile, setUploadingExperienceFile] = useState(false);
  const [pendingUploadFile, setPendingUploadFile] = useState<{
    file: File;
    previewText: string | null;
    isBinaryDeck: boolean;
    source: "file" | "paste";
  } | null>(null);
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

  // Step 3 BYOK state
  const presets = state?.llm?.presets?.length ? state.llm.presets : FALLBACK_PRESETS;
  const [selectedPreset, setSelectedPreset] = useState<string>('deepseek');
  const [baseUrl, setBaseUrl] = useState('https://api.deepseek.com/v1');
  const [modelName, setModelName] = useState('deepseek-chat');
  const [apiKey, setApiKey] = useState('');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showOverrideForm, setShowOverrideForm] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string; latencyMs?: number } | null>(null);

  // Step 4 Starter Pack ceremony state
  const [starterPack, setStarterPack] = useState<StarterPackPayload | null>(null);
  const [generatingPack, setGeneratingPack] = useState(false);
  const [packError, setPackError] = useState<string | null>(null);
  const [finishing, setFinishing] = useState(false);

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
    const matched = presets.find((p) => p.id === state.llm?.preset_id) ?? presets[0];
    if (matched) {
      setSelectedPreset(matched.id);
      setBaseUrl(state.llm?.base_url || matched.base_url);
      setModelName(state.llm?.model || matched.default_model);
    }
  }, [state]); // eslint-disable-line react-hooks/exhaustive-deps

  const activeIndustry = industries.find((ind) => ind.key === industryKey) ?? industries[0];
  const activePack = resolveActivePack(packCatalog, {
    industryKey,
    showRepoConnector: activeIndustry.show_repo_connector,
  });
  const repoScanEnabled = activePack.ui_capabilities.repo_scan !== false;
  const deviceAlreadyPaired = Boolean(state?.onboarding?.device_paired);
  const showDeviceStep = repoScanEnabled && !deviceAlreadyPaired;
  const totalSteps = showDeviceStep ? 5 : 4;

  function handleSelectIndustry(ind: IndustryCategoryItem) {
    profileTouchedRef.current = true;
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

  function handlePresetSelect(preset: LlmPresetItem) {
    setSelectedPreset(preset.id);
    if (!preset.custom) {
      setBaseUrl(preset.base_url);
      setModelName(preset.default_model);
    }
    setTestResult(null);
  }

  async function handleStep2Next() {
    if (activePack.id !== "ai-engineering") {
      setStep(3); // Preserve historical profile without rewriting a frozen industry.
      return;
    }
    setSavingStep2(true);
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
    } finally {
      setSavingStep2(false);
    }
  }

  async function handleTestAndSaveByok() {
    const activePreset = presets.find((p) => p.id === selectedPreset) ?? presets[0];
    if (!apiKey.trim()) {
      setTestResult({ ok: false, message: text('请先粘贴 API Key。', 'Please paste an API key first.') });
      return;
    }
    setTesting(true);
    setTestResult(null);
    try {
      const res = await authApi.testWorkspaceLlm({
        provider: activePreset?.provider || 'openai',
        base_url: baseUrl.trim() || activePreset?.base_url || '',
        model: modelName.trim() || activePreset?.default_model || '',
        api_key: apiKey.trim(),
        save_on_success: true,
      });
      if (res.ok) {
        setApiKey('');
        setTestResult({
          ok: true,
          latencyMs: res.latency_ms,
          message: text(
            `连通验证成功 · ${res.model || modelName} · 首响延迟 ${res.latency_ms} ms · 已加密保存至当前工作区`,
            `Connected · ${res.model || modelName} · ${res.latency_ms} ms · Encrypted & saved`,
          ),
        });
        await refresh();
      } else {
        setTestResult({ ok: false, message: res.error || text('连接测试失败，请检查密钥与地址。', 'Connection test failed.') });
      }
    } catch (err) {
      setTestResult({
        ok: false,
        message: err instanceof Error ? err.message : text('测通请求失败，请检查网络。', 'Connection check failed.'),
      });
    } finally {
      setTesting(false);
    }
  }

  const llmConfigured = Boolean(state?.llm?.configured || (state?.llm as { ready?: boolean } | undefined)?.ready);

  async function triggerStarterPackGeneration(force = false) {
    if (activePack.id !== "ai-engineering") return;
    setGeneratingPack(true);
    setPackError(null);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force });
      setStarterPack(res);
    } catch (err) {
      setPackError(
        err instanceof Error
          ? err.message
          : text('生成母题包时遇到问题，可重试或直接进入工作台。', 'Starter pack generation failed; retry or enter workspace.'),
      );
    } finally {
      setGeneratingPack(false);
    }
  }

  useEffect(() => {
    if (step !== 4) return;
    if (starterPack || generatingPack) return;
    if (activePack.id !== "ai-engineering") {
      void authApi.starterPack().then(setStarterPack).catch(() => setStarterPack({ status: "llm_unconfigured", generated_count: 0, items: [], message: text("咨询新建已冻结；已有资料仍可读取。", "Consulting creation is frozen; existing materials remain readable.") }));
      return;
    }
    if (llmConfigured) {
      void triggerStarterPackGeneration(false);
    } else {
      setStarterPack({
        status: 'llm_unconfigured',
        generated_count: 0,
        items: [],
      });
    }
  }, [step, llmConfigured]); // eslint-disable-line react-hooks/exhaustive-deps

  async function uploadExperienceFile(file: File, redactedText?: string, source: 'file' | 'paste' = 'file'): Promise<boolean> {
    if (state?.workspace?.is_demo) {
      setExperienceUploadStatus(text('演示工作区只读，未上传或保存经历。', 'Demo is read-only. No experience was uploaded or saved.'));
      return false;
    }
    setUploadingExperienceFile(true);
    setExperienceUploadStatus(null);
    try {
      // Only confirmed text leaves the browser. Never send the source filename or rule map.
      const suffix = /\.(pptx|pdf|docx)$/i.exec(file.name)?.[0].toLowerCase() || '.bin';
      const uploadName = `confirmed-experience-${crypto.randomUUID()}`;
      const payloadFile = redactedText !== undefined
        ? new File([redactedText], `${uploadName}.txt`, { type: 'text/plain;charset=utf-8' })
        : new File([file], `${uploadName}${suffix}`, { type: file.type });
      const form = new FormData();
      form.append('file', payloadFile);
      form.append('allow_external_model', 'false');
      const result = await api.upload<{ imported?: boolean; project?: { id?: number }; projects?: { id?: number }[] }>('/projects/scan-ephemeral-upload', form);
      const projectIds = [result.project?.id, ...(result.projects || []).map((project) => project.id)];
      if (result.imported !== true || !projectIds.some((id) => typeof id === 'number' && id > 0)) {
        throw new Error(text('服务器未返回已保存资料的回执，经历尚未标记完成。', 'No persisted material receipt was returned. Experience is not marked complete.'));
      }
      await markExperienceImported();
      if (source === 'paste' && redactedText !== undefined) {
        setExperienceDraft(redactedText);
        setSavedExperienceDraft(redactedText);
      }
      setExperienceSaved(true);
      setExperienceUploadStatus(redactedText !== undefined
        ? text('已保存确认后的文本；仅服务器解析，不调用外部模型，未发送原文件名或替换规则。', 'Confirmed text saved with server parsing only, without external-model processing, source filenames or replacement rules.')
        : text('已按确认将原件上传服务器解析保存，不调用外部模型；未声称本地脱敏。', 'Original file sent to the server as confirmed, parsed and saved without external-model processing. No local redaction was claimed.'));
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
    if (state?.workspace?.is_demo) {
      setExperienceUploadStatus(text('演示工作区只读，未上传或保存经历。', 'Demo is read-only. No experience was uploaded or saved.'));
      return;
    }
    try {
      const isText = isPlainTextUploadFile(file);
      setPendingUploadFile({ file, previewText: isText ? await file.text() : null, isBinaryDeck: !isText, source: 'file' });
    } catch {
      setExperienceUploadStatus(text('无法在本地读取文本；未上传文件，请转换为可读文本后重试。', 'Could not read text locally. Nothing was uploaded; convert it to readable text and retry.'));
    }
  }

  async function handleStep4Next(skipExperience = false) {
    if (uploadingExperienceFile || pendingUploadFile) return;
    if (!skipExperience && experienceDraft.trim() && experienceDraft !== savedExperienceDraft) {
      if (state?.workspace?.is_demo) {
        setExperienceUploadStatus(text('演示工作区只读，未上传或保存经历。', 'Demo is read-only. No experience was uploaded or saved.'));
        return;
      }
      setPendingUploadFile({ file: new File([experienceDraft], 'pasted-experience.txt', { type: 'text/plain' }), previewText: experienceDraft, isBinaryDeck: false, source: 'paste' });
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
      await handleFinish('/chat/exam');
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

  async function handleFinish(destination?: string) {
    setFinishing(true);
    try {
      await completeWizard(destination);
    } finally {
      setFinishing(false);
    }
  }

  const llmSourceLabel =
    state?.llm?.source === 'shared'
      ? text(
          `来源：实例共享默认模型（${state.llm?.model || state.llm?.provider}）· 账号每日共享额度 ¥${state.llm?.daily_limit_cny || '10.00'}`,
          `Source: Shared default (${state.llm?.model || state.llm?.provider}) · Account daily budget ¥${state.llm?.daily_limit_cny || '10.00'}`,
        )
      : state?.llm?.source === 'byok'
        ? text(
            `来源：工作区专属 BYOK（${state.llm?.model || state.llm?.provider}）· Fernet 路径加密`,
            `Source: Workspace BYOK (${state.llm?.model || state.llm?.provider}) · Fernet encrypted`,
          )
        : text(
            `来源：已有全局模型配置（${state?.llm?.model || state?.llm?.provider || 'ready'}）`,
            `Source: Existing owner model (${state?.llm?.model || state?.llm?.provider || 'ready'})`,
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
              onClick={() => {
                if (item.n < step) setStep(item.n);
              }}
            >
              <span className="cp-ob-step-num">{step > item.n ? '✓' : item.n}</span>
              <span>{text(item.zh, item.en)}</span>
            </button>
          ))}
        </nav>

        <button type="button" className="cp-ob-skip-btn" onClick={() => void skipWizard()}>
          {text('跳过向导 →', 'Skip wizard →')}
        </button>
      </header>

      <main className="cp-ob-main">
        {step === 1 && (
          <>
            <span className="cp-ob-step-tag">
              {text(`实证备战向导 · Step 1 / ${totalSteps}`, `Evidence-Driven Setup · Step 1 / ${totalSteps}`)}
            </span>
            <div className="cp-ob-account-strip" data-testid="cp-ob-account-strip">
              <span>
                {session.account
                  ? text(
                      `当前账号：${session.account.display_name || session.account.username} · 隔离工作区 ${session.activeWorkspace}`,
                      `Account: ${session.account.display_name || session.account.username} · Workspace ${session.activeWorkspace}`,
                    )
                  : session.requireAccount
                    ? text(
                        '云端账号已就绪检查 · Demo 工作区支持只读浏览，注册后可保存个人诊断档案与邀请码激活',
                        'Cloud account check · Browse Demo read-only or register with optional invite code',
                      )
                    : text(
                        `当前工作区：${session.activeWorkspace}（本地自部署无需注册，可直接继续）`,
                        `Workspace: ${session.activeWorkspace} (self-hosted local mode)`,
                      )}
              </span>
            </div>
            <div className="cp-ob-hero">
              <h1>
                {text(
                  '欢迎来到 InterviewBuddy，面试实证进阶工作台',
                  'Welcome to InterviewBuddy — Evidence-Driven Interview Mastery',
                )}
              </h1>
              <p>
                {text(
                  '当前新建聚焦 AI 工程岗位；咨询保留历史资料与课程契约。能力画像以真实独立作答证据为准。',
                  'New practice focuses on AI engineering. Consulting history and curriculum contracts remain available; mastery uses independent answer evidence.',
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
                    '支持单选、多选、填空、情境排错、自由问答、案例推演方案与代码设计 7 大实战题型，逐项 Rubric 定位差距。',
                    '7 adaptive question formats including structured Case & Proposal writing and Code design with strict rubric scoring.',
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
                    '针对失分条目召唤结构化拆解图、推演沙盘、对比矩阵与多轮苏格拉底追问，把核心方法论真正吃透。',
                    'Turn every missed criterion into interactive visual frameworks, comparison matrices, and Socratic coaching.',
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
                    '学完自动安排同能力维度独立新题复测，交叉核验原失分项通过后才点亮本工作区能力雷达。',
                    'Verify mastery with unseen questions in the same competency domain before updating your radar.',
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
                    '每个求职工作区拥有完全独立的题库、经历材料与能力树，切换行业或新建目标岗位互不干扰。',
                    'Each job workspace maintains strictly isolated questions, resume/case materials, and competency trees.',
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
              <h2>{text('选择所属行业赛道、目标岗位与学习内容方向', 'Select your industry, target role & study directions')}</h2>
              <p>
                {text(
                  '系统不混入任何无关行业的内置题库；AI 将完全依据你在此选定的行业、岗位与学习方向生成专属能力树和母题包。',
                  'No generic static question packs are mixed in. Your competency radar and starter pack are tailored strictly to your selection.',
                )}
              </p>
            </div>

            <div className="cp-ob-section">
              <span className="cp-ob-section-label">{text('1. 选择行业赛道', '1. Choose industry vertical')}</span>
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
              {activePack.tracks.length > 0 && (
                <div className="cp-ob-track-row" role="radiogroup" aria-label={text('细分出口轨', 'Career Track')}>
                  <span className="cp-ob-section-label">
                    {text('选择细分出口轨 (Track)', 'Select exit track')}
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
              <span className="cp-ob-section-label">{text('2. 目标岗位与可选 JD 摘要', '2. Target role & optional JD excerpt')}</span>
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
                placeholder={text('输入具体目标岗位，如：AI Agent 工程师 / 后端架构师 / 管理咨询顾问', 'e.g. AI Agent Engineer / Management Consultant')}
              />
              <button
                type="button"
                className="cp-auth-link-btn"
                style={{ alignSelf: 'flex-start' }}
                onClick={() => setShowJdBox((v) => !v)}
              >
                {showJdBox
                  ? text('收起岗位 JD 摘要 ▴', 'Hide JD excerpt ▴')
                  : text('+ 粘贴目标岗位 JD 核心要求（可选，让母题生成更贴合）▾', '+ Paste target JD requirements (optional) ▾')}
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
              <span className="cp-ob-section-label">{text('3. 通用资历阶段与职级刻度', '3. Seniority stage')}</span>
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
                {text('4. 要重点学习与考核的内容方向（多选或自定义，将直接生成工作区能力树与母题）', '4. Learning & assessment directions (multi-select or add custom)')}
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
                  placeholder={text('输入细分学习专题（如：Agent 架构 / 盈利诊断 Case / 分布式事务）回车添加', 'Type a custom topic and press Enter')}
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
                  ? text('AI 模型已就绪，下一步导入经历与生成专属母题包', 'AI model ready — next import experience & generate starter pack')
                  : text('连接你的 AI 模型密钥，开启专属母题生成与实时面试官', 'Connect your AI model key to unlock live starter pack generation')}
              </h2>
              <p>
                {text(
                  '密钥采用工作区绑定 Fernet 加密存储，绝不明文回显，也不会向任何其他账号或工作区共享。',
                  'Keys are sealed with workspace-bound Fernet encryption, never echoed in plaintext, and strictly isolated.',
                )}
              </p>
            </div>

            {llmConfigured && (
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
            )}

            {llmConfigured && !showOverrideForm ? (
              <button
                type="button"
                className="cp-auth-secondary-btn"
                onClick={() => setShowOverrideForm(true)}
              >
                {text('想改用当前工作区独立 API Key (BYOK)？展开配置 ▾', 'Prefer a dedicated workspace API key (BYOK)? Configure ▾')}
              </button>
            ) : (
              <div className="cp-ob-section">
                <span className="cp-ob-section-label">{text('选择模型服务商预设', 'Select provider preset')}</span>
                <div className="cp-ob-chip-row">
                  {presets.map((p) => {
                    const displayLabel = english
                      ? p.name_en || p.name || p.label || p.id
                      : p.name || p.label || p.id;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        className={`cp-ob-chip${selectedPreset === p.id ? ' is-active' : ''}`}
                        onClick={() => handlePresetSelect(p)}
                      >
                        {displayLabel}
                      </button>
                    );
                  })}
                </div>

                <div className="cp-ob-key-row">
                  <input
                    type="password"
                    aria-label="API Key"
                    className="cp-auth-input is-mono"
                    style={{ flex: 1 }}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={
                      presets.find((p) => p.id === selectedPreset)?.key_placeholder ||
                      'sk-••••••••••••••••••••••••'
                    }
                  />
                  <button
                    type="button"
                    className="cp-auth-secondary-btn"
                    disabled={testing}
                    onClick={() => void handleTestAndSaveByok()}
                  >
                    <Icon name="sparkles" size={14} />
                    <span>{testing ? text('测通中…', 'Testing…') : text('一键测通并保存', 'Test & save')}</span>
                  </button>
                </div>

                <button
                  type="button"
                  className="cp-auth-link-btn"
                  style={{ alignSelf: 'flex-start' }}
                  onClick={() => setShowAdvanced((v) => !v)}
                >
                  {showAdvanced
                    ? text('收起 Base URL 与模型名 ▴', 'Hide Base URL & model ▴')
                    : text('展开自定义 Base URL / 模型名 ▾', 'Customize Base URL / model ▾')}
                </button>

                {showAdvanced && (
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                    <input
                      type="url"
                      className="cp-auth-input is-mono"
                      aria-label="Base URL"
                      value={baseUrl}
                      onChange={(e) => setBaseUrl(e.target.value)}
                      placeholder="https://api.deepseek.com/v1"
                    />
                    <input
                      type="text"
                      className="cp-auth-input is-mono"
                      aria-label={text('模型名称', 'Model name')}
                      value={modelName}
                      onChange={(e) => setModelName(e.target.value)}
                      placeholder="deepseek-chat"
                    />
                  </div>
                )}

                {testResult && (
                  <div
                    role={testResult.ok ? 'status' : 'alert'}
                    className={testResult.ok ? 'cp-ob-prefill-banner' : 'cp-auth-alert'}
                  >
                    <span>{testResult.message}</span>
                  </div>
                )}
              </div>
            )}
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
              <h2>
                {generatingPack
                  ? text('正在按你的岗位与学习方向实时锻造专属母题包…', 'Generating your role-tailored starter question pack…')
                  : starterPack?.status === 'ready'
                    ? text(`已为你生成 ${starterPack.generated_count} 道岗位专属母题`, `${starterPack.generated_count} tailored starter questions ready`)
                    : text('准备生成岗位专属母题包', 'Tailored Starter Question Pack')}
              </h2>
              <p>
                {text(
                  '所有母题均经严格结构化 Schema 与逐项评分标准校验，仅保存在你当前的私有工作区题库中。',
                  'Every question is validated against strict rubric schemas and saved exclusively in your private workspace.',
                )}
              </p>
            </div>

            {generatingPack && (
              <div className="cp-ob-pack-loading" role="status">
                <Icon name="sparkles" size={18} />
                <span>
                  {text(
                    `正在围绕「${focusDomains.slice(0, 3).join(' · ')}」编排多题型诊断母题与逐项 Rubric…`,
                    `Authoring multi-format questions & rubrics for "${focusDomains.slice(0, 3).join(' · ')}"…`,
                  )}
                </span>
              </div>
            )}

            {packError && (
              <div className="cp-auth-alert" role="alert">
                <span>{packError}</span>
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  onClick={() => void triggerStarterPackGeneration(true)}
                >
                  {text('重新生成', 'Retry generation')}
                </button>
              </div>
            )}

            {!generatingPack && starterPack?.status === 'llm_unconfigured' && (
              <div className="cp-ob-prefill-banner" role="status">
                <Icon name="sparkles" size={15} />
                <span>
                  {starterPack.message ||
                    text(
                      '当前工作区暂未配置可用模型，因此保持纯净空题库（不塞入无关静态题）。进入工作台连接模型后，可在资料库一键生成专属母题包。',
                      'No LLM is configured yet, so your workspace stays clean with zero unrelated static questions. Connect a model anytime in Settings to generate your starter pack.',
                    )}
                </span>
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
                  ? text('粘贴简历 / 项目经历摘要或代码仓库说明（可选）', 'Paste resume/project highlights or repo note (optional)')
                  : text('粘贴 Case 经历摘要或上传 PPTX / PDF 报告（支持 NDA 脱敏）', 'Paste case highlights or upload PPTX / PDF deck (with NDA redaction)')}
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
                        '例如：主导 RAG 多路召回系统，PG halfvec 降内存 50%……（稍后也可在工作台上传 PDF 或绑定本地代码仓）',
                        'e.g., Built multi-stage RAG retrieval pipeline with halfvec...',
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
                      : text('上传材料（先检查隐私）', 'Upload material (review privacy first)')}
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

            {!generatingPack && llmConfigured && (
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
            {text('全程可跳过，随时可在 ⌘K 或设置页切换行业、重跑向导与连接设备', 'Skippable anytime · Switch industries or pair devices anytime')}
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
                disabled={generatingPack || finishing || uploadingExperienceFile || Boolean(pendingUploadFile)}
                onClick={() => void handleStep4Next(true)}
              >
                {showDeviceStep
                  ? text('跳过导入，进入连接设备', 'Skip import →')
                  : text('跳过导入，直接开启首次诊断', 'Skip & start diagnosis')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                disabled={generatingPack || finishing || uploadingExperienceFile || Boolean(pendingUploadFile)}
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
                    await handleFinish('/chat/exam');
                  })()
                }
              >
                {text('跳过连接，直接开启首次诊断', 'Skip & launch first diagnosis')}
              </button>
              <button
                type="button"
                className="cp-ob-cta-btn"
                disabled={finishing}
                onClick={() => void handleFinish('/chat/exam')}
              >
                {finishing
                  ? text('正在进入首次诊断…', 'Launching diagnosis…')
                  : text('完成并开启首次诊断 →', 'Finish & start diagnosis →')}
              </button>
            </>
          )}
        </div>
      </footer>

      <PrivacyRedactionModal
        open={Boolean(pendingUploadFile)}
        fileName={pendingUploadFile?.file.name ?? ''}
        previewText={pendingUploadFile?.previewText ?? null}
        isBinaryDeck={Boolean(pendingUploadFile?.isBinaryDeck)}
        binaryOriginalUpload={true}
        onCancel={() => {
          setPendingUploadFile(null);
          if (obFileInputRef.current) obFileInputRef.current.value = '';
        }}
        onConfirm={({ redactedText }) => {
          const target = pendingUploadFile;
          setPendingUploadFile(null);
          if (target) {
            void (async () => {
              const saved = await uploadExperienceFile(target.file, redactedText, target.source);
              if (saved && target.source === "paste") await advanceAfterExperience();
            })();
          }
        }}
      />
    </div>
  );
}

export default OnboardingWizard;
