import React from 'react';
import type { DocCalloutTone, DocCardIconKey } from './types';

export function DocCardIcon({ kind, size = 16 }: { kind: DocCardIconKey; size?: number }) {
  if (kind === 'briefcase') {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="2" y="4.8" width="12" height="8.6" rx="1.8" stroke="currentColor" strokeWidth="1.35" />
        <path
          d="M5.8 4.8V3.4C5.8 2.7 6.3 2.2 7 2.2H9C9.7 2.2 10.2 2.7 10.2 3.4V4.8"
          stroke="currentColor"
          strokeWidth="1.35"
        />
      </svg>
    );
  }
  if (kind === 'mic') {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="5.8" y="2" width="4.4" height="7.2" rx="2.2" stroke="currentColor" strokeWidth="1.35" />
        <path
          d="M3.5 7.5C3.5 10 5.5 11.8 8 11.8C10.5 11.8 12.5 10 12.5 7.5M8 11.8V14.2M5.8 14.2H10.2"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  if (kind === 'terminal') {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="1.8" y="2.5" width="12.4" height="11" rx="2" stroke="currentColor" strokeWidth="1.35" />
        <path
          d="M4.6 6.2L7 8.2L4.6 10.2M8.2 10.2H11.4"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.35" />
      <path
        d="M5.8 10.2L7 7L10.2 5.8L9 9L5.8 10.2Z"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function CalloutToneIcon({ tone, size = 14 }: { tone: DocCalloutTone; size?: number }) {
  if (tone === 'warn') {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M8 2.2L14.2 13.2H1.8L8 2.2Z"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinejoin="round"
        />
        <path d="M8 6.2V9.4M8 11.3V11.5" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" />
      </svg>
    );
  }
  if (tone === 'tip') {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M8 1.8V3.4M3.6 3.6L4.7 4.7M12.4 3.6L11.3 4.7M5.5 11.4H10.5M6.2 13.5H9.8M5.2 9.4C4.4 8.7 4 7.7 4 6.6C4 4.4 5.8 2.8 8 2.8C10.2 2.8 12 4.4 12 6.6C12 7.7 11.6 8.7 10.8 9.4C10.3 9.9 10 10.5 10 11.2H6C6 10.5 5.7 9.9 5.2 9.4Z"
          stroke="currentColor"
          strokeWidth="1.3"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.35" />
      <path d="M8 7.2V11M8 4.9V5.1" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

export function ArrowRightIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.5 8H12.5M9 4.5L12.5 8L9 11.5"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function ChevronDownIcon({ size = 14, rotated = false }: { size?: number; rotated?: boolean }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
      style={rotated ? { transform: 'rotate(180deg)', transition: 'transform 160ms ease' } : { transition: 'transform 160ms ease' }}
    >
      <path
        d="M4.2 6.2L8 10L11.8 6.2"
        stroke="currentColor"
        strokeWidth="1.45"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function CloseIcon({ size = 15 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M4 4L12 12M12 4L4 12"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function AnchorLinkIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M6.7 9.3L9.3 6.7M6 11.4L4.7 12.7C3.7 13.7 2.2 13.7 1.3 12.7C0.4 11.8 0.4 10.3 1.3 9.3L2.6 8M10 4.6L11.3 3.3C12.3 2.3 13.8 2.3 14.7 3.3C15.6 4.2 15.6 5.7 14.7 6.7L13.4 8"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function LearningLoopDiagram({ english = false }: { english?: boolean }) {
  const nodes = english
    ? [
        { code: '01 · Study /chat', sub: 'Explain · /grill · Voice', tone: 'accent' },
        { code: '02 · Exam /exam', sub: 'Unseen Qs · Sandbox · Mock', tone: 'seal' },
        { code: '03 · Retest /library', sub: 'Wrong Book · HTML Lessons', tone: 'neutral' },
        { code: '04 · Dossier /twin', sub: 'Pitch Cards · Profile · Proof', tone: 'online' },
      ]
    : [
        { code: '01 · 伴学 /chat', sub: '自由讲解 · /grill · 语音', tone: 'accent' },
        { code: '02 · 测评 /exam', sub: '独立新题 · 沙箱 · 语音', tone: 'seal' },
        { code: '03 · 复测 /library', sub: '失分复盘 · 错题 · 精讲', tone: 'neutral' },
        { code: '04 · 档案 /twin', sub: '口述卡 · 画像 · 实证', tone: 'online' },
      ];

  return (
    <div
      className="ib-docs-loop-frame"
      role="img"
      aria-label={
        english
          ? 'Four-step study, exam, retest, and prep dossier verification loop'
          : '伴学练习、严肃测评、错题复测与备战档案四步验证闭环'
      }
    >
      <div className="ib-docs-loop-track">
        {nodes.map((node, idx) => (
          <React.Fragment key={node.code}>
            <div className={`ib-docs-loop-node is-${node.tone}`}>
              <span className="ib-docs-loop-kicker">{node.code}</span>
              <span className="ib-docs-loop-sub">{node.sub}</span>
            </div>
            {idx < nodes.length - 1 && (
              <span className="ib-docs-loop-arrow" aria-hidden="true">
                <ArrowRightIcon size={13} />
              </span>
            )}
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}
