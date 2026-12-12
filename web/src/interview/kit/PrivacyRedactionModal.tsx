import { useEffect, useMemo, useState } from 'react';
import { ShieldAlert, Plus, Trash2, X } from 'lucide-react';
import { useLocale } from '../../i18n';
import {
  DEFAULT_NDA_RULE_PRESETS,
  applyRedactionRules,
  serializeRedactionMap,
  suggestNdaPatterns,
  type RedactionRule,
} from '../../lib/privacyRedactor';

export interface PrivacyRedactionConfirmPayload {
  rules: RedactionRule[];
  redactionMapJson: string;
  redactedText?: string;
}

export interface PrivacyRedactionModalProps {
  open: boolean;
  fileName: string;
  previewText?: string | null;
  isBinaryDeck?: boolean;
  binaryOriginalUpload?: boolean;
  initialRules?: RedactionRule[];
  onCancel: () => void;
  onConfirm: (payload: PrivacyRedactionConfirmPayload) => void;
}

function createEditableRules(initialRules?: RedactionRule[]): RedactionRule[] {
  if (initialRules && initialRules.length > 0) {
    return initialRules.map((r, idx) => ({
      id: r.id || `rule-${idx}`,
      find: r.find,
      replace: r.replace,
      caseSensitive: Boolean(r.caseSensitive),
    }));
  }
  return [{ id: 'rule-0', find: '', replace: '某头部消费品客户A' }];
}

export function PrivacyRedactionModal({
  open,
  fileName,
  previewText = null,
  isBinaryDeck = false,
  binaryOriginalUpload = false,
  initialRules,
  onCancel,
  onConfirm,
}: PrivacyRedactionModalProps) {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);

  const [rules, setRules] = useState<RedactionRule[]>(() => createEditableRules(initialRules));

  useEffect(() => {
    if (!open) return;
    setRules(createEditableRules(initialRules));
  }, [open, fileName, initialRules]);

  const activeRules = useMemo(
    () => rules.filter((r) => r.find.trim().length > 0),
    [rules],
  );

  const previewResult = useMemo(() => {
    if (previewText == null) return null;
    return applyRedactionRules(previewText, activeRules);
  }, [previewText, activeRules]);

  const detectedSuggestions = useMemo(() => {
    if (!previewText) return [];
    const existing = new Set(rules.map((r) => r.find.trim().toLowerCase()).filter(Boolean));
    return suggestNdaPatterns(previewText).filter(
      (s) => !existing.has(s.find.trim().toLowerCase()),
    );
  }, [previewText, rules]);

  if (!open) return null;

  function updateRule(idx: number, patch: Partial<RedactionRule>) {
    setRules((prev) => prev.map((item, i) => (i === idx ? { ...item, ...patch } : item)));
  }

  function addRule(find = '', replace = 'XX') {
    setRules((prev) => {
      const hasOnlyBlank = prev.length === 1 && !prev[0].find.trim();
      const nextItem: RedactionRule = {
        id: `rule-${Date.now()}-${prev.length}`,
        find,
        replace,
      };
      return hasOnlyBlank && find ? [nextItem] : [...prev, nextItem];
    });
  }

  function removeRule(idx: number) {
    setRules((prev) => {
      const next = prev.filter((_, i) => i !== idx);
      return next.length > 0 ? next : [{ id: 'rule-0', find: '', replace: '客户A' }];
    });
  }

  const originalUpload = isBinaryDeck && binaryOriginalUpload;

  function handleConfirm(skipRules = false) {
    const finalRules = skipRules || originalUpload ? [] : activeRules;
    const redactionMapJson = serializeRedactionMap(finalRules);
    const redactedText =
      previewText != null
        ? skipRules
          ? previewText
          : applyRedactionRules(previewText, finalRules).redactedText
        : undefined;
    onConfirm({
      rules: finalRules,
      redactionMapJson,
      redactedText,
    });
  }

  return (
    <div
      className="cp-dialog-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <section
        className="cp-dialog-panel cp-redaction-modal"
        role="dialog"
        aria-modal="true"
        aria-label={text('NDA 隐私脱敏替换', 'NDA Privacy Redaction')}
        data-testid="privacy-redaction-modal"
      >
        <header className="cp-dialog-header">
          <div className="cp-redaction-title-group">
            <ShieldAlert size={18} aria-hidden="true" />
            <div>
              <h2 className="cp-dialog-title">
                {originalUpload ? text('发送原件前隐私确认', 'Privacy confirmation before sending original') : text('上传前 NDA 隐私脱敏', 'Pre-Upload NDA Privacy Redaction')}
              </h2>
              <small className="cp-redaction-filename">{fileName}</small>
            </div>
          </div>
          <button
            type="button"
            className="cp-dialog-close"
            onClick={onCancel}
            aria-label={text('关闭脱敏弹窗', 'Close redaction dialog')}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </header>

        <div className="cp-redaction-threat-banner">
          {isBinaryDeck
            ? text(
                originalUpload ? '浏览器无法本地解析或脱敏此二进制文档。确认后，完整原件将发送服务器解析，正文及内嵌元数据可能含敏感信息；仅由服务器解析，不调用外部模型，也不会发送原文件名或替换规则。若不能发送原件，请取消并在本机转换为文本后导入。' : '此文档无法在浏览器本地预览脱敏。原件与替换规则将发送服务器解析；规则不代表已完成本地脱敏。若不能发送原件，请取消并转换为文本。',
                originalUpload ? 'This binary document cannot be parsed or redacted locally in the browser. Confirmation sends the complete original, including embedded metadata, to the server. It is parsed only on the server, without external-model processing, source filenames or replacement rules. Cancel and convert it to text locally if the original must stay private.' : 'This document cannot be redacted or previewed locally. The original and replacement rules will be sent to the server for parsing. Cancel and convert to text if the original must stay private.',
              )
            : text(
                binaryOriginalUpload ? '在浏览器本地预览和替换内容，确认后仅发送你选择的最终文本供服务器解析，不调用外部模型，不发送原文件名或替换规则。请核对预览中是否仍有敏感信息。' : '可在浏览器本地预览替换结果；请先确认当前上传流程发送的内容及规则。',
                binaryOriginalUpload ? 'Review and replace content locally. Confirmation sends only the final text for server parsing, without external-model processing, source filenames or replacement rules. Check for remaining sensitive information.' : 'Preview replacements locally and check which content and rules this upload flow sends before confirming.',
              )}
        </div>

        {!originalUpload && (<>
        <div className="cp-redaction-presets">
          <span className="cp-redaction-section-label">
            {text('常用 NDA 替换模板（点击填入）：', 'Quick NDA presets:')}
          </span>
          <div className="cp-redaction-chip-row">
            {DEFAULT_NDA_RULE_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                className="cp-redaction-chip"
                onClick={() => addRule(preset.find, preset.replace)}
              >
                {text(preset.labelZh, preset.labelEn)}
              </button>
            ))}
            {detectedSuggestions.map((s) => (
              <button
                key={s.find}
                type="button"
                className="cp-redaction-chip is-detected"
                onClick={() => addRule(s.find, s.replace)}
              >
                {text(`识别：${s.find} → ${s.replace}`, `Detected: ${s.find} → ${s.replace}`)}
              </button>
            ))}
          </div>
        </div>

        <div className="cp-redaction-rules">
          <div className="cp-redaction-rules-head">
            <span className="cp-redaction-section-label">
              {text('自定义敏感词替换对', 'Custom Find & Replace Rules')}
            </span>
            <button
              type="button"
              className="ial-button"
              data-testid="privacy-add-rule-btn"
              onClick={() => addRule('', '客户B')}
            >
              <Plus size={14} aria-hidden="true" />
              <span>{text('添加规则', 'Add rule')}</span>
            </button>
          </div>

          <div className="cp-redaction-rule-list">
            {rules.map((rule, idx) => {
              const matchInfo = previewResult?.matches.find(
                (m) => m.find.toLowerCase() === rule.find.trim().toLowerCase(),
              );
              return (
                <div key={rule.id || idx} className="cp-redaction-rule-row">
                  <input
                    type="text"
                    className="cp-auth-input"
                    data-testid={`privacy-rule-find-${idx}`}
                    aria-label={text(`敏感词 ${idx + 1}`, `Sensitive term ${idx + 1}`)}
                    placeholder={text('真实客户名 / 金额 / 标的名', 'Real client name / figure / target')}
                    value={rule.find}
                    onChange={(e) => updateRule(idx, { find: e.target.value })}
                  />
                  <span className="cp-redaction-arrow" aria-hidden="true">→</span>
                  <input
                    type="text"
                    className="cp-auth-input"
                    data-testid={`privacy-rule-replace-${idx}`}
                    aria-label={text(`替换为 ${idx + 1}`, `Replace with ${idx + 1}`)}
                    placeholder={text('脱敏占位（如：客户A / XX亿）', 'Redacted alias (e.g. Client A)')}
                    value={rule.replace}
                    onChange={(e) => updateRule(idx, { replace: e.target.value })}
                  />
                  {previewResult && rule.find.trim() ? (
                    <span className="cp-redaction-match-pill">
                      {matchInfo ? `${matchInfo.count}` : '0'}
                    </span>
                  ) : null}
                  <button
                    type="button"
                    className="cp-dialog-close"
                    aria-label={text(`删除规则 ${idx + 1}`, `Remove rule ${idx + 1}`)}
                    onClick={() => removeRule(idx)}
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </div>
              );
            })}
          </div>
        </div>

        </>)}

        {previewResult && (
          <div className="cp-redaction-preview-box" data-testid="privacy-redaction-preview">
            <div className="cp-redaction-preview-head">
              <strong>{text('脱敏预览', 'Redacted Preview')}</strong>
              <span className="cp-redaction-match-pill">
                {text(
                  `已匹配 ${previewResult.totalReplacements} 处敏感词`,
                  `${previewResult.totalReplacements} match(es) replaced`,
                )}
              </span>
            </div>
            <pre className="cp-redaction-preview-pre">
              {previewResult.redactedText}
            </pre>
          </div>
        )}

        <footer className="cp-dialog-actions cp-redaction-actions">
          <button
            type="button"
            className="ial-button"
            data-testid="privacy-redaction-cancel"
            onClick={onCancel}
          >
            {text('取消', 'Cancel')}
          </button>
          {!originalUpload && (
          <button
            type="button"
            className="ial-button"
            data-testid="privacy-redaction-skip"
            onClick={() => handleConfirm(true)}
          >
            {text('无需脱敏直接上传', 'Upload without redaction')}
          </button>
          )}
          <button
            type="button"
            className="ial-button ial-primary"
            data-testid="privacy-redaction-confirm"
            onClick={() => handleConfirm(false)}
          >
            {originalUpload ? text('确认将原件上传至服务器', 'Confirm sending original to server') : text('确认预览内容并继续', 'Confirm Preview & Upload')}
          </button>
        </footer>
      </section>
    </div>
  );
}

export default PrivacyRedactionModal;
