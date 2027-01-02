import React, { useMemo, useState } from 'react';
import { CheckIcon, CopyIcon } from '../EditorialArtwork';
import { BYO_AI_INDUSTRY_PRESETS, buildByoAiBankPrompt } from './byoAiPrompt';

export interface ByoAiPromptCardProps {
  english?: boolean;
  compact?: boolean;
  onJumpToPasteImport?: () => void;
}

export default function ByoAiPromptCard({
  english = false,
  compact = false,
  onJumpToPasteImport,
}: ByoAiPromptCardProps) {
  const [presetKey, setPresetKey] = useState<string>(BYO_AI_INDUSTRY_PRESETS[0].key);
  const [industryName, setIndustryName] = useState<string>(
    english ? BYO_AI_INDUSTRY_PRESETS[0].nameEn : BYO_AI_INDUSTRY_PRESETS[0].nameZh,
  );
  const [targetRole, setTargetRole] = useState<string>(
    english ? BYO_AI_INDUSTRY_PRESETS[0].sampleRoleEn : BYO_AI_INDUSTRY_PRESETS[0].sampleRoleZh,
  );
  const [focusTopics, setFocusTopics] = useState<string>(
    english ? BYO_AI_INDUSTRY_PRESETS[0].sampleTopicsEn : BYO_AI_INDUSTRY_PRESETS[0].sampleTopicsZh,
  );
  const [questionCount, setQuestionCount] = useState<number>(20);
  const [practicalFormat, setPracticalFormat] = useState<'coding' | 'case_proposal'>('case_proposal');
  const [showPreview, setShowPreview] = useState<boolean>(!compact);
  const [copied, setCopied] = useState<boolean>(false);

  const text = (zh: string, en: string) => (english ? en : zh);

  const promptText = useMemo(
    () =>
      buildByoAiBankPrompt({
        industryName,
        industryKey: presetKey,
        targetRole,
        focusTopics,
        questionCount,
        practicalFormat,
        english,
      }),
    [industryName, presetKey, targetRole, focusTopics, questionCount, practicalFormat, english],
  );

  const selectPreset = (key: string) => {
    const found = BYO_AI_INDUSTRY_PRESETS.find((p) => p.key === key);
    setPresetKey(key);
    if (found) {
      setIndustryName(english ? found.nameEn : found.nameZh);
      setTargetRole(english ? found.sampleRoleEn : found.sampleRoleZh);
      setFocusTopics(english ? found.sampleTopicsEn : found.sampleTopicsZh);
      setPracticalFormat(found.practicalFormat);
    }
    setCopied(false);
  };

  const handleCopyPrompt = async () => {
    try {
      await navigator.clipboard.writeText(promptText);
      setCopied(true);
      setTimeout(() => setCopied(false), 2200);
    } catch {
      // Fallback textarea selection if clipboard API is unavailable
      const ta = document.createElement('textarea');
      ta.value = promptText;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      setCopied(true);
      setTimeout(() => setCopied(false), 2200);
    }
  };

  return (
    <section
      className={`ib-byo-ai-card ${compact ? 'is-compact' : ''}`}
      data-testid="ib-byo-ai-guide"
      aria-label={text('用你自己的 AI 生成行业题库包', 'Generate any industry bank with your own AI')}
    >
      <div className="ib-byo-ai-head">
        <div>
          <h3>{text('还没看到你的行业？用你自己的 AI 3 步生成专属题库包', 'Missing your industry? Generate a bank with your own AI in 3 steps')}</h3>
          <p>
            {text(
              '复制下方 Prompt 发给 ChatGPT / Claude / Gemini / DeepSeek，将 AI 返回的 JSON 直接粘贴到工作台即可零消耗无损导入。',
              'Copy this prompt into ChatGPT, Claude, Gemini, or DeepSeek, then paste the returned JSON directly into InterviewBuddy.',
            )}
          </p>
        </div>
        <div className="ib-byo-ai-steps" aria-hidden="true">
          <span>1. {text('填行业与题数', 'Pick industry')}</span>
          <span>→</span>
          <span>2. {text('复制 Prompt 给 AI', 'Copy prompt')}</span>
          <span>→</span>
          <span>3. {text('粘贴 JSON 导入', 'Paste & import')}</span>
        </div>
      </div>

      <div className="ib-byo-ai-presets" role="group" aria-label={text('行业快捷模板', 'Industry presets')}>
        {BYO_AI_INDUSTRY_PRESETS.map((p) => (
          <button
            key={p.key}
            type="button"
            className={`ib-banks-pill ${presetKey === p.key ? 'is-active' : ''}`}
            onClick={() => selectPreset(p.key)}
          >
            {english ? p.nameEn : p.nameZh}
          </button>
        ))}
        <button
          type="button"
          className={`ib-banks-pill ${presetKey === 'custom-industry' ? 'is-active' : ''}`}
          onClick={() => {
            setPresetKey('custom-industry');
            setIndustryName('');
            setTargetRole('');
            setFocusTopics('');
            setCopied(false);
          }}
        >
          {text('自定义行业', 'Custom')}
        </button>
      </div>

      <div className="ib-byo-ai-fields">
        <label className="ib-byo-field">
          <span>{text('目标行业', 'Industry')}</span>
          <input
            type="text"
            value={industryName}
            onChange={(e) => {
              setIndustryName(e.target.value);
              setCopied(false);
            }}
            placeholder={text('如：新能源汽车三电 / 跨境电商运营 / 涉外律师', 'e.g. EV Battery Engineering / BioTech / Law')}
          />
        </label>
        <label className="ib-byo-field">
          <span>{text('目标岗位与级别', 'Target role')}</span>
          <input
            type="text"
            value={targetRole}
            onChange={(e) => {
              setTargetRole(e.target.value);
              setCopied(false);
            }}
            placeholder={text('如：高级产品经理（3-5 年）', 'e.g. Senior PM (3-5 yrs)')}
          />
        </label>
        <label className="ib-byo-field ib-byo-field-count">
          <span>{text('生成题数', 'Count')}</span>
          <select
            value={questionCount}
            onChange={(e) => {
              setQuestionCount(Number(e.target.value));
              setCopied(false);
            }}
          >
            <option value={10}>10 {text('题（快速试跑）', 'qs (Quick)')}</option>
            <option value={20}>20 {text('题（推荐）', 'qs (Recommended)')}</option>
            <option value={30}>30 {text('题（深度专练）', 'qs (Deep)')}</option>
          </select>
        </label>
      </div>

      <label className="ib-byo-field ib-byo-field-wide">
        <span>{text('重点考察模块（逗号分隔）', 'Key focus topics')}</span>
        <input
          type="text"
          value={focusTopics}
          onChange={(e) => {
            setFocusTopics(e.target.value);
            setCopied(false);
          }}
          placeholder={text('输入你想重点攻克的 3-4 个能力模块', 'Enter 3-4 core topics')}
        />
      </label>

      <div className="ib-byo-ai-actions">
        <button
          type="button"
          className="ib-banks-btn ib-banks-btn-primary"
          data-testid="ib-copy-byo-ai-prompt"
          onClick={handleCopyPrompt}
        >
          {copied ? <CheckIcon size={14} /> : <CopyIcon size={14} />}
          <span>
            {copied
              ? text('已复制 Prompt，直接贴进 AI 执行', 'Prompt copied — paste into your AI')
              : text('一键复制 AI 生成 Prompt', 'Copy AI Generation Prompt')}
          </span>
        </button>

        {onJumpToPasteImport ? (
          <button
            type="button"
            className="ib-banks-btn ib-banks-btn-secondary"
            data-testid="ib-byo-ai-paste-cta"
            onClick={onJumpToPasteImport}
          >
            {text('已有 JSON？去粘贴导入 →', 'Have JSON? Paste & Import →')}
          </button>
        ) : null}

        <button
          type="button"
          className="ib-banks-btn ib-banks-btn-ghost"
          onClick={() => setShowPreview((v) => !v)}
          aria-expanded={showPreview}
        >
          {showPreview ? text('收起 Prompt 预览 ▴', 'Hide Prompt ▴') : text('查看 Prompt 内容 ▾', 'Preview Prompt ▾')}
        </button>
      </div>

      {showPreview ? (
        <pre className="ib-byo-ai-preview" data-testid="ib-byo-ai-prompt-preview">
          <code>{promptText}</code>
        </pre>
      ) : null}
    </section>
  );
}
