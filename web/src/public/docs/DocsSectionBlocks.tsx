import React, { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CheckIcon, CopyIcon } from '../EditorialArtwork';
import { ArrowRightIcon, CalloutToneIcon, ChevronDownIcon, DocCardIcon } from './DocsVisuals';
import type {
  DocCallout,
  DocFaqItem,
  DocPathCard,
  DocStaticCodeBlock,
  DocStepItem,
  DocTableBlock,
  DocTrackView,
  LocalizedText,
} from './types';

type PickFn = (item: LocalizedText) => string;

async function copyTextToClipboard(value: string): Promise<boolean> {
  try {
    const clipboard = globalThis.navigator?.clipboard;
    if (!clipboard?.writeText) return false;
    await clipboard.writeText(value);
    return true;
  } catch {
    return false;
  }
}

export function DocsTable({ table, pick }: { table: DocTableBlock; pick: PickFn }) {
  return (
    <table className="ib-docs-table">
      <thead>
        <tr>
          {table.headers.map((h, idx) => (
            <th key={idx}>{pick(h)}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {table.rows.map((row, rIdx) => (
          <tr key={rIdx}>
            {row.map((cell, cIdx) => (
              <td key={cIdx}>{pick(cell)}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function PathCardGrid({ cards, pick }: { cards: DocPathCard[]; pick: PickFn }) {
  return (
    <div className="ib-docs-path-grid" data-testid="ib-docs-path-grid">
      {cards.map((card) => (
        <Link
          key={card.id}
          to={card.to}
          className="ib-docs-path-card"
          data-testid={`ib-docs-path-${card.id}`}
        >
          <span className="ib-docs-path-card-head">
            <span className="ib-docs-path-card-title-row">
              <span className="ib-docs-path-card-icon">
                <DocCardIcon kind={card.icon} size={16} />
              </span>
              <span className="ib-docs-path-card-title">{pick(card.title)}</span>
            </span>
            <span className="ib-docs-path-card-arrow" aria-hidden="true">
              <ArrowRightIcon size={14} />
            </span>
          </span>
          <span className="ib-docs-path-card-summary">{pick(card.summary)}</span>
        </Link>
      ))}
    </div>
  );
}

export function StepList({ steps, pick }: { steps: DocStepItem[]; pick: PickFn }) {
  return (
    <ol className="ib-docs-steps" data-testid="ib-docs-steps">
      {steps.map((item) => (
        <li key={item.step} className="ib-docs-step-row">
          <span className="ib-docs-step-badge" aria-hidden="true">
            {item.step}
          </span>
          <div className="ib-docs-step-body">
            <div className="ib-docs-step-head">
              <span className="ib-docs-step-title">{pick(item.title)}</span>
              {item.routeTag && <span className="ib-docs-step-route">{pick(item.routeTag)}</span>}
            </div>
            <p className="ib-docs-step-desc">{pick(item.description)}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}

export function TrackSwitcher({
  tracks,
  pick,
  english,
}: {
  tracks: DocTrackView[];
  pick: PickFn;
  english: boolean;
}) {
  const [searchParams] = useSearchParams();
  const requestedTrack = searchParams.get('track');
  const [activeId, setActiveId] = useState<DocTrackView['id']>(() => {
    const matched = tracks.find((t) => t.id === requestedTrack);
    return matched?.id ?? tracks[0]?.id ?? 'ai-engineering';
  });

  useEffect(() => {
    if (!requestedTrack) return;
    const matched = tracks.find((t) => t.id === requestedTrack);
    if (matched) setActiveId(matched.id);
  }, [requestedTrack, tracks]);

  const active = tracks.find((t) => t.id === activeId) ?? tracks[0];
  if (!active) return null;

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, idx: number) => {
    if (tracks.length < 2) return;
    let nextIdx = -1;
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % tracks.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + tracks.length) % tracks.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = tracks.length - 1;
    if (nextIdx >= 0) {
      event.preventDefault();
      setActiveId(tracks[nextIdx].id);
    }
  };

  return (
    <div className="ib-docs-track-wrap" data-testid="ib-docs-track-switcher">
      <div
        className="ib-docs-track-tabs"
        role="tablist"
        aria-label={english ? 'Select career track' : '切换求职方向'}
      >
        {tracks.map((tr, idx) => {
          const isAct = tr.id === active.id;
          return (
            <button
              key={tr.id}
              id={`ib-docs-track-tab-${tr.id}`}
              type="button"
              role="tab"
              tabIndex={isAct ? 0 : -1}
              aria-selected={isAct}
              aria-controls={`ib-docs-track-panel-${tr.id}`}
              data-testid={`ib-docs-track-tab-${tr.id}`}
              className={`ib-docs-track-tab ${isAct ? 'is-active' : ''}`}
              onClick={() => setActiveId(tr.id)}
              onKeyDown={(e) => handleTabKeyDown(e, idx)}
            >
              {pick(tr.label)}
            </button>
          );
        })}
      </div>

      <div
        id={`ib-docs-track-panel-${active.id}`}
        className="ib-docs-track-panel"
        role="tabpanel"
        aria-labelledby={`ib-docs-track-tab-${active.id}`}
        data-testid={`ib-docs-track-panel-${active.id}`}
      >
        <p className="ib-docs-track-summary">{pick(active.summary)}</p>
        {active.table && <DocsTable table={active.table} pick={pick} />}
        {active.bullets && (
          <ul className="ib-docs-bullets">
            {active.bullets.map((b, idx) => (
              <li key={idx}>{pick(b)}</li>
            ))}
          </ul>
        )}
        {active.tip && (
          <div className="ib-docs-track-tip">
            <CalloutToneIcon tone="tip" size={14} />
            <span>{pick(active.tip)}</span>
          </div>
        )}
      </div>
    </div>
  );
}

export function DocsCalloutBox({ callout, pick }: { callout: DocCallout; pick: PickFn }) {
  return (
    <div className={`ib-docs-callout is-${callout.tone}`}>
      <div className="ib-docs-callout-head">
        <CalloutToneIcon tone={callout.tone} size={14} />
        <span className="ib-docs-callout-title">{pick(callout.title)}</span>
      </div>
      <div className="ib-docs-callout-body">{pick(callout.body)}</div>
    </div>
  );
}

export function CopyableCodeBlock({
  block,
  english,
  testIdPrefix,
}: {
  block: DocStaticCodeBlock;
  english: boolean;
  testIdPrefix: string;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const ok = await copyTextToClipboard(block.code);
    if (ok) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    }
  };

  return (
    <div className="ib-ed-code-box ib-docs-code-box" data-testid={testIdPrefix}>
      <div className="ib-ed-code-head ib-docs-code-head">
        <span>{block.label}</span>
        <button
          type="button"
          className="ib-docs-code-copy-btn"
          data-testid={`${testIdPrefix}-copy`}
          onClick={() => void handleCopy()}
          aria-label={
            copied
              ? english
                ? 'Copied code'
                : '已复制代码'
              : english
                ? 'Copy code'
                : '复制代码'
          }
        >
          {copied ? <CheckIcon size={12} /> : <CopyIcon size={12} />}
          <span aria-live="polite">
            {copied ? (english ? 'Copied' : '已复制') : english ? 'Copy' : '复制'}
          </span>
        </button>
      </div>
      <pre className="ib-ed-code-pre">
        <code>{block.code}</code>
      </pre>
    </div>
  );
}

export function FaqAccordionList({
  faqs,
  pick,
  english,
}: {
  faqs: DocFaqItem[];
  pick: PickFn;
  english: boolean;
}) {
  const [openIds, setOpenIds] = useState<Set<string>>(() => new Set(faqs[0] ? [faqs[0].id] : []));
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const toggle = (id: string) => {
    setOpenIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleCopyCmd = async (id: string, cmd: string) => {
    const ok = await copyTextToClipboard(cmd);
    if (ok) {
      setCopiedId(id);
      setTimeout(() => setCopiedId((cur) => (cur === id ? null : cur)), 1800);
    }
  };

  return (
    <div className="ib-docs-faq-list" data-testid="ib-docs-faq-list">
      {faqs.map((item) => {
        const isOpen = openIds.has(item.id);
        const panelId = `faq-panel-${item.id}`;
        return (
          <div key={item.id} className={`ib-docs-faq-item ${isOpen ? 'is-open' : ''}`}>
            <button
              type="button"
              className="ib-docs-faq-trigger"
              aria-expanded={isOpen}
              aria-controls={panelId}
              data-testid={`ib-docs-faq-trigger-${item.id}`}
              onClick={() => toggle(item.id)}
            >
              <span className="ib-docs-faq-q">{pick(item.question)}</span>
              <span className="ib-docs-faq-chev">
                <ChevronDownIcon size={14} rotated={isOpen} />
              </span>
            </button>
            {isOpen && (
              <div id={panelId} className="ib-docs-faq-panel" data-testid={`ib-docs-faq-panel-${item.id}`}>
                <p className="ib-docs-faq-a">{pick(item.answer)}</p>
                {item.command && (
                  <div className="ib-docs-faq-cmd">
                    <pre>
                      <code>{item.command}</code>
                    </pre>
                    <button
                      type="button"
                      className="ib-docs-code-copy-btn"
                      onClick={() => void handleCopyCmd(item.id, item.command!)}
                    >
                      {copiedId === item.id ? <CheckIcon size={12} /> : <CopyIcon size={12} />}
                      <span>
                        {copiedId === item.id
                          ? english
                            ? 'Copied'
                            : '已复制'
                          : english
                            ? 'Copy'
                            : '复制'}
                      </span>
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
