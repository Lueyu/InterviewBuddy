import { type KeyboardEvent, useState } from "react";
import { triggerTactile } from "./tactileFeedback";

type RadarDomain = {
  key: string;
  name: string;
  current: number | null;
  target: number;
  status?: string;
};

type HonestRadarProps<T extends RadarDomain = RadarDomain> = {
  domains: ReadonlyArray<T>;
  selectedKey?: string | null;
  onSelectDomain?: (domain: T) => void;
  ariaLabel?: string;
  emptyLabel?: string;
  unknownLabel?: string;
  targetLabel?: string;
};

const RADAR_CX = 190;
const RADAR_CY = 128;
const RADAR_RADIUS = 72;
const GRID_LEVELS = [0.25, 0.5, 0.75, 1] as const;
const UNKNOWN_RADIUS_RATIO = 0.35;

function isDomainUnknown(domain: RadarDomain): boolean {
  return (
    domain.current === null ||
    !Number.isFinite(domain.current) ||
    domain.current < 0 ||
    (domain.status ?? "").trim().toUpperCase() === "UNKNOWN"
  );
}

function radarPoint(index: number, count: number, ratio: number) {
  const angle = (index / count) * Math.PI * 2 - Math.PI / 2;
  const x = Number((RADAR_CX + Math.cos(angle) * RADAR_RADIUS * ratio).toFixed(2));
  const y = Number((RADAR_CY + Math.sin(angle) * RADAR_RADIUS * ratio).toFixed(2));
  return { x, y, cosine: Math.cos(angle) };
}

function clampRatio(value: number | null | undefined, ceiling: number): number {
  if (
    value === null ||
    value === undefined ||
    !Number.isFinite(value) ||
    value < 0 ||
    ceiling <= 0
  ) {
    return 0;
  }
  return Math.min(1, Math.max(0, value / ceiling));
}

function formatAxisLabel(name: string): string {
  return name.length > 12 ? `${name.slice(0, 11)}…` : name;
}

function formatSafeTarget(target: number): string {
  return Number.isFinite(target) && target >= 0 ? String(target) : "—";
}

/** Honest competency radar that preserves observed polygons/edges even with UNKNOWN spokes. */
export function HonestRadar<T extends RadarDomain = RadarDomain>({
  domains,
  selectedKey,
  onSelectDomain,
  ariaLabel = "能力域实证雷达图：展示已实证能力与岗位目标及未实证维度。",
  emptyLabel = "雷达图至少需要三个岗位能力域。",
  unknownLabel = "未实证",
  targetLabel = "目标",
}: HonestRadarProps<T>) {
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);
  const count = domains.length;

  if (count < 3) {
    return <p className="cp-radar-empty">{emptyLabel}</p>;
  }

  const finiteValues: number[] = [];
  for (const domain of domains) {
    if (Number.isFinite(domain.target) && domain.target > 0) {
      finiteValues.push(domain.target);
    }
    if (!isDomainUnknown(domain) && domain.current !== null && domain.current > 0) {
      finiteValues.push(domain.current);
    }
  }
  const ceiling = Math.max(5, ...finiteValues);

  const polygonPoints = (getRatio: (domain: T) => number) =>
    domains
      .map((domain, index) => {
        const { x, y } = radarPoint(index, count, getRatio(domain));
        return `${x},${y}`;
      })
      .join(" ");

  const measuredVertices = domains.flatMap((domain, index) => {
    if (isDomainUnknown(domain)) {
      return [];
    }
    return [radarPoint(index, count, clampRatio(domain.current, ceiling))];
  });

  return (
    <svg
      className="cp-radar-svg"
      viewBox="0 0 380 256"
      role={onSelectDomain ? "group" : "img"}
      aria-label={ariaLabel}
    >
      {GRID_LEVELS.map((level) => (
        <polygon key={level} points={polygonPoints(() => level)} className="cp-radar-grid" />
      ))}

      <polygon
        points={polygonPoints((domain) => clampRatio(domain.target, ceiling))}
        className="cp-radar-target"
      />

      {measuredVertices.length >= 3 ? (
        <polygon
          data-testid="cp-radar-observed"
          points={measuredVertices.map((pt) => `${pt.x},${pt.y}`).join(" ")}
          className="cp-radar-observed"
        />
      ) : null}

      {measuredVertices.length === 2 ? (
        <line
          data-testid="cp-radar-observed"
          x1={measuredVertices[0].x}
          y1={measuredVertices[0].y}
          x2={measuredVertices[1].x}
          y2={measuredVertices[1].y}
          className="cp-radar-observed-edge"
        />
      ) : null}

      {domains.map((domain, index) => {
        const unknown = isDomainUnknown(domain);
        const isSelected = selectedKey !== undefined && selectedKey === domain.key;
        const isHovered = hoveredKey === domain.key;
        const outer = radarPoint(index, count, 1);
        const labelPt = radarPoint(index, count, 1.16);
        const dotPt = unknown
          ? radarPoint(index, count, UNKNOWN_RADIUS_RATIO)
          : radarPoint(index, count, clampRatio(domain.current, ceiling));

        const targetDisplay = formatSafeTarget(domain.target);
        const summary = unknown
          ? `${domain.name} · ${unknownLabel} (${targetLabel} ${targetDisplay})`
          : `${domain.name} · ${domain.current} / ${targetDisplay}`;

        const handleKeyDown = (event: KeyboardEvent<SVGGElement>) => {
          if (!onSelectDomain) return;
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault?.();
            triggerTactile("detent");
            onSelectDomain(domain);
          }
        };

        const interactiveProps = onSelectDomain
          ? {
              role: "button" as const,
              tabIndex: 0,
              "aria-label": summary,
              "aria-pressed": selectedKey !== undefined ? isSelected : undefined,
              onClick: () => {
                triggerTactile("detent");
                onSelectDomain(domain);
              },
              onKeyDown: handleKeyDown,
              onMouseEnter: () => {
                if (hoveredKey !== domain.key) {
                  triggerTactile("tick");
                }
                setHoveredKey(domain.key);
              },
              onMouseLeave: () => setHoveredKey((prev) => (prev === domain.key ? null : prev)),
            }
          : {};

        return (
          <g
            key={domain.key}
            data-domain-key={domain.key}
            data-unknown={unknown ? "true" : "false"}
            data-selected={isSelected ? "true" : "false"}
            className={`cp-radar-spoke${onSelectDomain ? " is-interactive" : ""}${isSelected ? " is-selected" : ""}${isHovered ? " is-hovered" : ""}`}
            {...interactiveProps}
          >
            <title>{summary}</title>
            <line
              x1={RADAR_CX}
              y1={RADAR_CY}
              x2={outer.x}
              y2={outer.y}
              className={unknown ? "cp-radar-axis-unknown" : "cp-radar-axis"}
            />
            <circle
              cx={dotPt.x}
              cy={dotPt.y}
              r={isSelected || isHovered ? 5 : 4}
              className={unknown ? "cp-radar-dot-unknown" : "cp-radar-dot"}
            />
            <text
              x={labelPt.x}
              y={labelPt.y}
              textAnchor={
                labelPt.cosine > 0.18 ? "start" : labelPt.cosine < -0.18 ? "end" : "middle"
              }
              dominantBaseline="middle"
              className={`cp-radar-label${unknown ? " is-unknown" : ""}`}
            >
              {formatAxisLabel(domain.name)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
