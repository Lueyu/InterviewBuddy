import { useState, type CSSProperties } from "react";
import { useLocale } from "../../i18n";
import { MetricWatercolorBrush } from "../kit/ConsoleArtwork";
import {
  DegradedNoLlmBanner,
  GenerationProvenancePill,
  ProvenanceBadge,
} from "../kit/EditorialProvenance";

interface JdBattlegroundItem {
  requirement: string;
  evidence?: string;
  reason?: string;
}

export interface JdBattlegroundCardData {
  id?: string;
  type: "jd_battleground_card";
  title?: string;
  summary?: string;
  jd_id?: number;
  jd_title?: string;
  company?: string;
  duration_minutes?: 15 | 30 | 45;
  green_home: JdBattlegroundItem[];
  yellow_defense: JdBattlegroundItem[];
  red_danger: JdBattlegroundItem[];
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
  model_id?: string | null;
  tokens_used?: number | null;
}

interface JdBattlegroundCardProps {
  block: JdBattlegroundCardData;
  language?: "zh-CN" | "en";
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
}

export function JdBattlegroundCard({ block, language, onStartMock }: JdBattlegroundCardProps) {
  const ctxLocale = useLocale();
  const isEn = (language || (ctxLocale === "en" ? "en" : "zh-CN")) === "en";
  const [duration, setDuration] = useState<15 | 30 | 45>(block.duration_minutes || 30);

  const zones: Array<{
    key: string;
    title: string;
    tone: "celadon" | "amber" | "cinnabar";
    items: JdBattlegroundItem[];
    accent: string;
  }> = [
    {
      key: "green",
      title: isEn ? "Home Turf" : "主场优势",
      tone: "celadon",
      items: block.green_home || [],
      accent: "var(--cp-status-pass-fg, #216E4E)",
    },
    {
      key: "yellow",
      title: isEn ? "Defense Zone" : "防守设防",
      tone: "amber",
      items: block.yellow_defense || [],
      accent: "var(--cp-status-partial-fg, #9A5B13)",
    },
    {
      key: "red",
      title: isEn ? "High Risk" : "高危盲区",
      tone: "cinnabar",
      items: block.red_danger || [],
      accent: "var(--cp-status-gap-fg, #A8382B)",
    },
  ];

  return (
    <section
      className="cp-jd-battleground-card"
      aria-label={block.jd_title || "JD Battleground"}
      data-testid="jd-battleground-card"
    >
      <DegradedNoLlmBanner
        generationMode={block.generation_mode}
        degraded={block.degraded}
        degradedReason={block.degraded_reason}
        testId="jd-battleground-degraded-banner"
      />
      <div className="ib-v5-section-head cp-jd-battleground-head">
        <div className="ib-v5-hub-toolbar cp-jd-battleground-meta">
          <strong className="cp-jd-battleground-title">
            {block.title || block.jd_title || (isEn ? "JD Battleground Map" : "在投 JD 战况图")}
          </strong>
          {block.company ? <span className="ib-v5-section-sub cp-jd-battleground-company">{block.company}</span> : null}
          <GenerationProvenancePill
            generationMode={block.generation_mode}
            degraded={block.degraded}
            modelId={block.model_id}
            tokensUsed={block.tokens_used}
          />
        </div>
        <div className="ib-v5-hub-toolbar cp-jd-duration-group">
          {([15, 30, 45] as const).map((mins) => (
            <button
              key={mins}
              type="button"
              className={`ib-v5-btn ib-v5-btn--sm${duration === mins ? " ib-v5-btn--primary" : ""}`}
              onClick={() => setDuration(mins)}
            >
              {isEn ? `${mins}m` : `${mins}分钟`}
            </button>
          ))}
        </div>
      </div>

      <div className="ib-v5-grid-3 cp-jd-battleground-zones">
        {zones.map((z) => (
          <div
            key={z.key}
            className="cp-jd-zone-box"
            style={{ "--cp-jd-zone-accent": z.accent } as CSSProperties}
          >
            <div className="ib-v5-section-head cp-jd-zone-head">
              <span className="ib-v5-section-title">{z.title}</span>
              <MetricWatercolorBrush value={z.items.length} tone={z.tone} />
            </div>
            {z.items.length === 0 ? (
              <div className="ib-v5-section-sub">{isEn ? "None" : "暂无条目"}</div>
            ) : (
              <ul className="ib-v5-hairline-list cp-jd-zone-list">
                {z.items.map((it, idx) => (
                  <li key={idx} className="ib-v5-hairline-row cp-jd-zone-row">
                    <div className="cp-jd-zone-item">
                      <div className="cp-jd-zone-req">{it.requirement}</div>
                      {it.evidence ? (
                        <ProvenanceBadge source="code_ast" anchor={it.evidence} />
                      ) : it.reason ? (
                        <div className="ib-v5-section-sub cp-jd-zone-reason">{it.reason}</div>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>

      <div className="ib-v5-hub-toolbar">
        <button
          type="button"
          className="ib-v5-btn ib-v5-btn--cinnabar"
          onClick={() => onStartMock?.(duration, block)}
        >
          {isEn ? `Start Voice Mock (${duration}m)` : `开始语音模拟面 (${duration} 分钟)`}
        </button>
      </div>
    </section>
  );
}

