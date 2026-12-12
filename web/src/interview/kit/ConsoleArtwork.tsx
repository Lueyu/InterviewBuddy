import type { CSSProperties } from "react";
import type { CanonicalQuestionFormat } from "../exam/examState";

/**
 * Rectilinear manuscript corner brackets & fine margin ticks for the console canvas.
 * Explicitly omits any curved dark fiber scratch lines per user sign-off.
 */
export function YunlongStationeryBackdrop({ className }: { className?: string }) {
  return (
    <div className={className ?? "ib-v32-stationery-backdrop"} aria-hidden="true">
      <svg
        width="1216"
        height="848"
        viewBox="0 0 1216 848"
        fill="none"
        preserveAspectRatio="none"
        className="ib-v32-stationery-corners"
      >
        <g>
          <path d="M32 76V36H72M26 84V30H80" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.13" />
          <path d="M1184 76V36H1144M1190 84V30H1136" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.13" />
          <path d="M32 772V812H72M26 764V818H80" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.13" />
          <path d="M1184 772V812H1144M1190 764V818H1136" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.13" />
          <path d="M32 140H112" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.06" />
          <path d="M32 180H96" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.05" />
          <path d="M32 220H80" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.04" />
          <path d="M1104 668H1184" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.05" />
          <path d="M1120 708H1184" stroke="var(--text-accent, #2A5568)" strokeOpacity="0.06" />
          <path
            d="M32 360H42M32 384H38M32 408H42M32 432H38M32 456H42"
            stroke="var(--text-accent, #2A5568)"
            strokeOpacity="0.13"
          />
          <path
            d="M1174 360H1184M1178 384H1184M1174 408H1184M1178 432H1184"
            stroke="var(--text-accent, #2A5568)"
            strokeOpacity="0.13"
          />
        </g>
      </svg>
    </div>
  );
}

/** Hand-drawn curved cinnabar vertical brush stroke for the active sidebar hub item (5x20). */
export function SidebarBrushMark() {
  return (
    <svg width="5" height="20" viewBox="0 0 5 20" fill="none" aria-hidden="true">
      <path
        d="M2.8 1.5C1.6 7 1.8 13.5 3.1 18.5"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="2.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

/** Subtle dashed flight trail + paper-plane watermark above the bottom sidebar switcher (184x54). */
export function SidebarPaperPlaneWatermark() {
  return (
    <svg
      width="184"
      height="54"
      viewBox="0 0 184 54"
      fill="none"
      aria-hidden="true"
      className="ib-v32-rail-watermark"
    >
      <path
        d="M12 42C12.3299 41.9746 12.6579 41.946 12.984 41.9143M152 16C151.752 16.2476 151.506 16.492 151.261 16.7331M15.9015 41.5422C16.5522 41.4395 17.1957 41.3247 17.8325 41.1988M20.7001 40.5479C21.3369 40.3849 21.9673 40.2115 22.5919 40.0285M25.3931 39.1343C26.0133 38.9204 26.6284 38.6981 27.2389 38.4684M29.9728 37.3814C30.5771 37.1289 31.1775 36.8704 31.7748 36.6069M34.4529 35.3864C35.0454 35.1086 35.6357 34.8273 36.2242 34.5436M38.8681 33.2517C39.4548 32.9622 40.0407 32.6719 40.6264 32.3817M43.2654 31.0801C43.8528 30.7927 44.441 30.5071 45.0306 30.2243M47.6949 28.9753C48.2896 28.7038 48.8865 28.4369 49.4864 28.1755M52.2014 27.0427C52.808 26.8016 53.4185 26.5676 54.0335 26.3416M56.8163 25.3882C57.4373 25.1914 58.0634 25.004 58.6954 24.827M61.5496 24.1108C62.1836 23.9704 62.824 23.8414 63.4713 23.7245M66.3837 23.2899C67.0262 23.2141 67.6758 23.151 68.3329 23.1011M71.2761 22.9707C71.9205 22.9623 72.5723 22.9669 73.232 22.9854M76.172 23.1562C76.8124 23.2125 77.4602 23.2818 78.1158 23.3647M81.0233 23.8135C81.347 23.8723 81.6725 23.9345 82 24C82.3379 24.0676 82.6736 24.1362 83.007 24.2057M85.9869 24.8641C86.6539 25.0195 87.3118 25.178 87.9611 25.3391M90.9179 26.1031C91.5794 26.2805 92.232 26.4597 92.8762 26.6397M95.8131 27.4807C96.4712 27.673 97.1207 27.8651 97.7623 28.0559M100.688 28.93C101.345 29.1265 101.995 29.3199 102.638 29.5093M105.566 30.353C106.227 30.5378 106.882 30.716 107.53 30.8863M110.494 31.6133C111.162 31.7641 111.825 31.9037 112.485 32.0306M115.495 32.5196C116.171 32.6074 116.845 32.6788 117.517 32.7322M120.565 32.8443C121.241 32.8389 121.917 32.8125 122.596 32.7633M125.624 32.3891C126.283 32.2732 126.946 32.1338 127.614 31.9692M130.529 31.0967C131.156 30.8762 131.787 30.6325 132.425 30.3645M135.19 29.0661C135.777 28.7621 136.37 28.4372 136.968 28.0906M139.564 26.4762C140.113 26.1113 140.668 25.7282 141.229 25.3262M143.667 23.4912C144.188 23.0801 144.715 22.653 145.247 22.2094M147.557 20.2138C148.054 19.7689 148.557 19.3101 149.065 18.8369"
        stroke="var(--text-muted, #787166)"
        strokeOpacity="0.24"
        strokeWidth="1.2"
        strokeLinecap="round"
      />
      <path
        d="M152 16L166 10L160 24L152 16Z"
        stroke="var(--text-muted, #787166)"
        strokeOpacity="0.32"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
      <circle cx="82" cy="24" r="2" fill="var(--text-seal, #A8382B)" fillOpacity="0.32" />
    </svg>
  );
}

/** Hub 1 (/chat): Fountain-Pen Nib, Ink Trail, Refracting Mini-Lens & Node Constellation (244x92). */
export function ChatFountainPenDoodle() {
  return (
    <svg
      width="244"
      height="92"
      viewBox="0 0 244 92"
      fill="none"
      aria-hidden="true"
      className="ib-v32-spot-doodle"
      data-testid="chat-fountain-pen-doodle"
    >
      <path
        d="M18 66L36 42L46 52L22 70L18 66Z"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.45"
        strokeLinejoin="round"
      />
      <path
        d="M36 42L48 28L58 38L46 52"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.45"
        strokeLinejoin="round"
      />
      <path d="M18 66L29 55" stroke="var(--text-seal, #A8382B)" strokeWidth="1.4" strokeLinecap="round" />
      <path
        d="M22 70C22.3954 70.1582 22.7862 70.3015 23.1724 70.4305M114 52C113.576 52 113.16 52.0251 112.75 52.0737M25.5421 71.0593C26.381 71.2231 27.198 71.3191 27.9949 71.3543M30.4518 71.2708C31.2795 71.1774 32.0856 71.02 32.8724 70.8076M35.2013 70.005C35.9563 69.689 36.6943 69.3267 37.4176 68.9275M39.5227 67.6437C40.2036 67.1909 40.8728 66.7116 41.5327 66.2145M43.4718 64.69C44.1099 64.1703 44.741 63.6415 45.3674 63.1122M47.2505 61.517C47.8851 60.9818 48.517 60.4551 49.1487 59.9457M51.1034 58.4368C51.7804 57.9415 52.46 57.4768 53.1451 57.0541M55.3096 55.8805C56.069 55.5295 56.8384 55.2415 57.6216 55.0308M60.0514 54.6428C60.85 54.6042 61.6656 54.6537 62.5015 54.8046M64.8649 55.4899C65.2388 55.6389 65.6171 55.8086 66 56C66.4173 56.2087 66.8142 56.4241 67.1918 56.6457M69.4049 58.1814C70.1399 58.7855 70.7724 59.4177 71.3187 60.0681M72.8387 62.2811C73.2914 63.0982 73.6455 63.9254 73.9298 64.7451M74.6404 67.3405C74.8394 68.2711 74.9835 69.1644 75.1209 69.9909M75.6713 72.6317C75.9806 73.6412 76.4246 74.3821 77.208 74.7288M79.8498 74.7385C80.5623 74.56 81.395 74.2634 82.3718 73.8342M84.7959 72.6524C85.1805 72.4497 85.5816 72.2324 86 72C86.3745 71.8127 86.7432 71.6177 87.1064 71.4155M89.2405 70.1094C89.9373 69.6444 90.6136 69.1555 91.272 68.6484M93.2102 67.0654C93.8452 66.5185 94.4644 65.9585 95.0706 65.3914M96.8729 63.6547C97.4721 63.0628 98.0603 62.4699 98.6404 61.8822M100.4 60.1015C100.998 59.5 101.59 58.9117 102.181 58.3442M104.021 56.6489C104.665 56.0851 105.312 55.5557 105.964 55.0706M108.052 53.6961C108.793 53.2754 109.547 52.9213 110.32 52.6474"
        stroke="var(--text-secondary, #57524A)"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <path
        d="M141.978 22.5946L118.157 25.5195C113.224 26.1252 109.715 30.6157 110.321 35.5492L113.977 65.3256C114.583 70.2591 119.073 73.7674 124.007 73.1617L147.828 70.2368C152.761 69.631 156.27 65.1406 155.664 60.2071L152.008 30.4307C151.402 25.4972 146.912 21.9888 141.978 22.5946Z"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.5"
      />
      <path d="M111.174 42.497L152.861 37.3785" stroke="var(--border-hairline, #DDD7C8)" />
      <path d="M113.124 58.3778L154.811 53.2592" stroke="var(--border-hairline, #DDD7C8)" />
      <path
        d="M116.241 50.9425L131.774 37.9527L149.622 43.8213"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
      <circle cx="131.774" cy="37.9527" r="2.6" fill="var(--text-seal, #A8382B)" />
      <path d="M154 46L184 34L212 48" stroke="var(--text-accent, #2A5568)" strokeWidth="1.5" strokeLinecap="round" />
      <path d="M184 34L198 64" stroke="var(--text-accent, #2A5568)" strokeWidth="1.4" strokeLinecap="round" />
      <circle
        cx="184"
        cy="34"
        r="3.5"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.5"
      />
      <circle cx="212" cy="48" r="3.5" fill="var(--text-seal, #A8382B)" />
      <circle
        cx="198"
        cy="64"
        r="3"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.4"
      />
      <path
        d="M166 16V24M162 20H170"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
      <path
        d="M226 26L228 31L233 33L228 35L226 40L224 35L219 33L224 31L226 26Z"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Warm amber watercolor brush highlight under the central greeting (168x16). */
export function WarmBrushHighlight() {
  return (
    <svg
      width="168"
      height="16"
      viewBox="0 0 168 16"
      fill="none"
      aria-hidden="true"
      className="ib-v32-greeting-brush"
    >
      <path
        d="M4 10C48 5 118 6 164 9"
        stroke="var(--ib-brush-amber, #EFE1C4)"
        strokeWidth="11"
        strokeLinecap="round"
      />
    </svg>
  );
}

/** Hand-drawn paper-swallow doodle perched on the top-right corner of the composer (46x32). */
export function ComposerSwallowDoodle() {
  return (
    <svg
      width="46"
      height="32"
      viewBox="0 0 46 32"
      fill="none"
      aria-hidden="true"
      className="ib-v32-composer-swallow"
    >
      <path
        d="M4 26C4.33224 25.9169 4.66102 25.8287 4.9865 25.7356M24 15C23.718 15.188 23.4361 15.3782 23.1539 15.5701M7.40838 24.9348C8.05021 24.6941 8.6794 24.4354 9.29722 24.1615M11.5939 23.0513C12.1997 22.7349 12.7953 22.4058 13.382 22.0667M15.5626 20.7418C16.1393 20.3756 16.7085 20.0027 17.2718 19.6259M19.3791 18.1872C19.9413 17.7974 20.4992 17.4075 21.0543 17.0205"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.2"
        strokeLinecap="round"
      />
      <path
        d="M24 11L43 4L34 22L30 15L24 11Z"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      <path d="M43 4L30 15" stroke="var(--text-primary, #1C1A17)" strokeWidth="1.2" />
    </svg>
  );
}

/** Hub 3 (/twin): Compass-Astrolabe & Profile Contour Doodle (112x56). */
export function TwinCompassDoodle() {
  return (
    <svg
      width="112"
      height="56"
      viewBox="0 0 112 56"
      fill="none"
      aria-hidden="true"
      className="ib-v32-spot-doodle"
      data-testid="twin-compass-doodle"
    >
      <circle
        cx="34"
        cy="28"
        r="19"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.35"
        strokeDasharray="3 3"
      />
      <path d="M34 12V44M18 28H50" stroke="var(--text-muted, #787166)" strokeLinecap="round" />
      <path
        d="M27 35L31 25L41 21L37 31L27 35Z"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      <circle cx="34" cy="28" r="2.2" fill="var(--text-seal, #A8382B)" />
      <path
        d="M58 36C66 34 70 18 78 18C84 18 85 26 89 27C86 31 86 38 92 42"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      <path
        d="M96 14L98 18L102 20L98 22L96 26L94 22L90 20L94 18L96 14Z"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.15"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Carved -6deg Cinnabar Square Seal for verified code/evidence artifacts (52x52). */
export function CarvedCodeProofSeal({
  english = false,
  style,
}: {
  english?: boolean;
  style?: CSSProperties;
}) {
  return (
    <span
      className="ib-v32-carved-seal"
      style={style}
      role="img"
      aria-label={english ? "[Code Proof]" : "[代码实证]"}
      title={english ? "[Code Proof] Verified against repository" : "[代码实证] 已核对源码与实证锚点"}
      data-testid="twin-carved-code-seal"
    >
      <span className="ib-v32-sr-only">{english ? "[Code Proof]" : "[代码实证]"}</span>
      <svg width="48" height="48" viewBox="0 0 48 48" fill="none" aria-hidden="true">
        <rect
          x="2"
          y="2"
          width="44"
          height="44"
          rx="4"
          fill="var(--text-seal-bg, #F7EAE7)"
          fillOpacity="0.62"
          stroke="var(--text-seal, #A8382B)"
          strokeWidth="2.1"
        />
        <rect
          x="5.5"
          y="5.5"
          width="37"
          height="37"
          rx="2"
          stroke="var(--text-seal, #A8382B)"
          strokeWidth="0.9"
          strokeDasharray="6 2.2"
        />
        <text
          x="24"
          y="20.5"
          textAnchor="middle"
          fill="var(--text-seal, #A8382B)"
          fontSize={english ? "9.5" : "12"}
          fontWeight="700"
          fontFamily="var(--font-serif)"
        >
          {english ? "CODE" : "代码"}
        </text>
        <text
          x="24"
          y="34.5"
          textAnchor="middle"
          fill="var(--text-seal, #A8382B)"
          fontSize={english ? "9.5" : "12"}
          fontWeight="700"
          fontFamily="var(--font-serif)"
        >
          {english ? "PROOF" : "实证"}
        </text>
      </svg>
    </span>
  );
}

/** Watercolor highlighter brush stroke behind key numerals (42x14). */
export function MetricWatercolorBrush({
  value,
  tone,
}: {
  value: number;
  tone: "celadon" | "amber" | "cinnabar";
}) {
  const formatted = String(value).padStart(2, "0");
  const strokeVar =
    tone === "celadon"
      ? "var(--ib-brush-celadon, #CBE6D8)"
      : tone === "amber"
        ? "var(--ib-brush-amber, #F3DEC0)"
        : "var(--ib-brush-cinnabar, #F4D3CE)";
  const textClass =
    tone === "celadon" ? "is-celadon" : tone === "amber" ? "is-amber" : "is-cinnabar";

  return (
    <span className={`ib-v32-metric-brush ${textClass}`}>
      <svg width="42" height="14" viewBox="0 0 42 14" fill="none" aria-hidden="true">
        <path d="M3 9C14 5 29 6 39 8" stroke={strokeVar} strokeWidth="10" strokeLinecap="round" />
      </svg>
      <strong className="cp-tabular">{formatted}</strong>
    </span>
  );
}

/** Hub 2 (/exam): Tuning-Fork, Hourglass & Red-Pen Checkmark Doodle (124x50). */
export function ExamTuningForkDoodle() {
  return (
    <svg
      width="124"
      height="50"
      viewBox="0 0 124 50"
      fill="none"
      aria-hidden="true"
      className="ib-v32-spot-doodle"
      data-testid="exam-tuning-fork-doodle"
    >
      <path
        d="M22 12V24C22 28.5 29 28.5 29 24V12M25.5 28V40"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <path
        d="M14 15C11 19 11 23 14 27M37 15C40 19 40 23 37 27"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
      <path
        d="M56 13H72M58 13C58 21 64 24 64 25M70 13C70 21 64 24 64 25M56 37H72M58 37C58 29 64 26 64 25M70 37C70 29 64 26 64 25"
        stroke="var(--text-secondary, #57524A)"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      <circle cx="64" cy="33" r="2" fill="var(--text-seal, #A8382B)" />
      <path
        d="M88 33L95 28L108 15"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path d="M86 37C95 35 104 35 114 36" stroke="var(--text-seal, #A8382B)" strokeWidth="1.2" strokeLinecap="round" />
    </svg>
  );
}

/** Bespoke 16x16 Dai-Qing & Cinnabar monoline glyphs for the 6+1 exam question formats. */
export function ExamFormatMonolineGlyph({ format }: { format: CanonicalQuestionFormat }) {
  switch (format) {
    case "single_choice":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="5.5" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" />
          <circle cx="8" cy="8" r="2" fill="var(--text-seal, #A8382B)" />
        </svg>
      );
    case "multi_choice":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <rect x="2.5" y="2.5" width="11" height="11" rx="2.5" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" />
          <path d="M5.5 8L7.2 9.8L10.8 6" stroke="var(--text-seal, #A8382B)" strokeWidth="1.3" strokeLinecap="round" />
        </svg>
      );
    case "fill_blank":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M2 12H14M4 5H7M9 5H12" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" strokeLinecap="round" />
        </svg>
      );
    case "spot_bug":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="7.5" cy="7.5" r="4.5" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" />
          <path d="M11 11L14 14" stroke="var(--text-seal, #A8382B)" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      );
    case "open":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M3 13L7 4L13 3L12 9L3 13Z" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" strokeLinejoin="round" />
        </svg>
      );
    case "case_proposal":
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <rect x="2.5" y="3" width="11" height="10" rx="2" stroke="var(--text-accent, #2A5568)" strokeWidth="1.3" />
          <path d="M5.5 6.5H10.5M5.5 9.5H8.5" stroke="var(--text-seal, #A8382B)" strokeWidth="1.2" strokeLinecap="round" />
        </svg>
      );
    case "code":
    default:
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M5.5 4.5L2.5 8L5.5 11.5M10.5 4.5L13.5 8L10.5 11.5"
            stroke="var(--text-accent, #2A5568)"
            strokeWidth="1.3"
            strokeLinecap="round"
          />
        </svg>
      );
  }
}

/** Hub 4 (/library): Cassette-Reel & Acoustic Bookmark Doodle (116x46). */
export function LibraryReelWaveDoodle() {
  return (
    <svg
      width="116"
      height="46"
      viewBox="0 0 116 46"
      fill="none"
      aria-hidden="true"
      className="ib-v32-spot-doodle"
      data-testid="library-reel-doodle"
    >
      <rect
        x="8"
        y="10"
        width="48"
        height="26"
        rx="6"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.35"
      />
      <circle cx="22" cy="23" r="4.5" stroke="var(--text-primary, #1C1A17)" strokeWidth="1.3" />
      <circle cx="42" cy="23" r="4.5" stroke="var(--text-primary, #1C1A17)" strokeWidth="1.3" />
      <path d="M22 18.5H42" stroke="var(--text-muted, #787166)" strokeWidth="1.1" />
      <path
        d="M66 23H71L75 15L80 31L85 18L89 27L93 23H106"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Hub 5 (/plugins): Skeleton-Key & Modular-Socket Doodle (132x52). */
export function PluginsKeySocketDoodle() {
  return (
    <svg
      width="132"
      height="52"
      viewBox="0 0 132 52"
      fill="none"
      aria-hidden="true"
      className="ib-v32-spot-doodle"
      data-testid="plugins-key-socket-doodle"
    >
      <circle cx="24" cy="26" r="10" stroke="var(--text-accent, #2A5568)" strokeWidth="1.4" />
      <circle cx="24" cy="26" r="3.5" stroke="var(--text-muted, #787166)" strokeWidth="1.2" />
      <path
        d="M34 26H64M54 26V34M60 26V32"
        stroke="var(--text-primary, #1C1A17)"
        strokeWidth="1.45"
        strokeLinecap="round"
      />
      <path
        d="M70 26H71.2M73.5 26H75.8M78.2 26H80.5M82.8 26H84"
        stroke="var(--text-seal, #A8382B)"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <rect
        x="90"
        y="13"
        width="28"
        height="26"
        rx="6"
        fill="var(--bg-surface, #FFFEFA)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.4"
      />
      <circle
        cx="90"
        cy="26"
        r="4"
        fill="var(--bg-paper, #F6F3EC)"
        stroke="var(--text-accent, #2A5568)"
        strokeWidth="1.3"
      />
      <circle cx="106" cy="26" r="2.6" fill="var(--text-online, #216E4E)" />
    </svg>
  );
}
