import React, { useId, useState } from 'react';

export function EditorialBrandMark({ size = 28, className = '' }: { size?: number; className?: string }) {
  return (
    <svg
      className={`ib-ed-brandmark ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 28 28"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="14" cy="14" r="11.2" stroke="currentColor" strokeWidth="1.45" />
      <path
        d="M14 4.8V8.2M14 19.8V23.2M4.8 14H8.2M19.8 14H23.2"
        stroke="var(--text-accent)"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      <path
        d="M10.1 17.9L12.4 12.4L17.9 10.1L15.6 15.6L10.1 17.9Z"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinejoin="round"
      />
      <circle cx="14" cy="14" r="1.95" fill="var(--text-seal)" />
    </svg>
  );
}

export function SunIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="3.1" stroke="currentColor" strokeWidth="1.35" />
      <path
        d="M8 1.6V3.1M8 12.9V14.4M1.6 8H3.1M12.9 8H14.4M3.5 3.5L4.6 4.6M11.4 11.4L12.5 12.5M12.5 3.5L11.4 4.6M4.6 11.4L3.5 12.5"
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function MoonIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M12.8 10.2A5.3 5.3 0 0 1 5.8 3.2a5.35 5.35 0 1 0 7 7Z"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function SearchIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7.1" cy="7.1" r="4.6" stroke="currentColor" strokeWidth="1.4" />
      <path d="M10.6 10.6L13.8 13.8" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

export function ArrowUpRightIcon({ size = 12 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 14 14" fill="none" aria-hidden="true">
      <path
        d="M3.5 10.5L10.5 3.5M5.2 3.5H10.5V8.8"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function CopyIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="5.2" y="5.2" width="8.2" height="8.2" rx="1.6" stroke="currentColor" strokeWidth="1.3" />
      <path
        d="M3.4 10.6H2.8A1.4 1.4 0 0 1 1.4 9.2V2.8A1.4 1.4 0 0 1 2.8 1.4H9.2A1.4 1.4 0 0 1 10.6 2.8V3.4"
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function CheckIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3 8.4L6.4 11.8L13.2 4.6"
        stroke="currentColor"
        strokeWidth="1.55"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function MenuIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 18 18" fill="none" aria-hidden="true">
      <path d="M2.5 5H15.5M2.5 9H15.5M2.5 13H11.5" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" />
    </svg>
  );
}

export function CarvedCinnabarSeal({
  english = false,
  size = 52,
  topText,
  bottomText,
}: {
  english?: boolean;
  size?: number;
  topText?: string;
  bottomText?: string;
}) {
  const line1 = topText ?? (english ? 'CODE' : '代码');
  const line2 = bottomText ?? (english ? 'PROOF' : '实证');
  return (
    <svg
      className="ib-ed-seal"
      data-testid="carved-cinnabar-seal"
      width={size}
      height={size}
      viewBox="0 0 56 56"
      fill="none"
      aria-hidden="true"
    >
      <rect
        x="3"
        y="3"
        width="50"
        height="50"
        rx="3"
        stroke="var(--text-seal)"
        strokeWidth="2.35"
        strokeDasharray="19 1.8 33 2"
      />
      <rect x="7.5" y="7.5" width="41" height="41" rx="1.5" stroke="var(--text-seal)" strokeWidth="1.05" />
      <text
        x="28"
        y="24"
        textAnchor="middle"
        fill="var(--text-seal)"
        fontFamily="var(--font-serif)"
        fontSize={english ? '10.5' : '13'}
        fontWeight="700"
      >
        {line1}
      </text>
      <text
        x="28"
        y="41.5"
        textAnchor="middle"
        fill="var(--text-seal)"
        fontFamily="var(--font-serif)"
        fontSize={english ? '10.5' : '13'}
        fontWeight="700"
      >
        {line2}
      </text>
    </svg>
  );
}

export function RedPenDoubleLoop() {
  return (
    <svg
      className="ib-ed-redpen-loop"
      viewBox="0 0 220 72"
      preserveAspectRatio="none"
      fill="none"
      aria-hidden="true"
    >
      <path
        className="ib-ed-stroke-draw"
        pathLength={1}
        vectorEffect="non-scaling-stroke"
        d="M14 38 C 9 14, 62 6, 116 8 C 171 10, 208 21, 204 39 C 199 57, 143 65, 89 63 C 34 61, 6 49, 17 30 C 26 15, 86 11, 152 15"
        stroke="var(--text-seal)"
        strokeWidth="1.9"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function RedPenUnderline() {
  return (
    <svg
      className="ib-ed-redpen-underline"
      viewBox="0 0 320 14"
      preserveAspectRatio="none"
      fill="none"
      aria-hidden="true"
    >
      <path
        className="ib-ed-stroke-draw"
        pathLength={1}
        vectorEffect="non-scaling-stroke"
        d="M4 9 C 86 4, 212 4, 316 8 M 28 12 C 122 8, 224 8, 294 11"
        stroke="var(--text-seal)"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function HeroCalibrationArtwork({ english = false }: { english?: boolean }) {
  const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const clipId = `ib-cal-lens-${rawId}`;
  const gridId = `ib-mm-grid-${rawId}`;

  // Lens rect dimensions: 232 x 192 -> center (116, 96)
  const [lensPos, setLensPos] = useState<{ x: number; y: number }>({ x: 174, y: 66 });
  const [drawCycle, setDrawCycle] = useState(0);

  const handlePointerMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const relX = ((event.clientX - rect.left) / rect.width) * 540;
    const relY = ((event.clientY - rect.top) / rect.height) * 356;
    const clampedX = Math.max(20, Math.min(520 - 232, relX - 116));
    const clampedY = Math.max(18, Math.min(334 - 192, relY - 96));
    setLensPos({ x: clampedX, y: clampedY });
  };

  const atomicLensTransform = `translate(${lensPos.x.toFixed(1)} ${lensPos.y.toFixed(1)}) rotate(-4 116 96)`;

  return (
    <div className="ib-ed-hero-art-wrap" data-testid="ib-hero-calibration-art">
      <svg
        viewBox="0 0 540 296"
        className="ib-ed-hero-svg"
        onPointerMove={handlePointerMove}
        onClick={() => {
          setDrawCycle((c) => c + 1);
          setLensPos((prev) => (prev.x > 160 ? { x: 86, y: 68 } : { x: 174, y: 54 }));
        }}
        role="img"
        aria-label={
          english
            ? 'Fountain-pen tangled draft refracted by a -4 degree calibration magnifier lens into verified local code paths'
            : '手绘钢笔草稿经 -4° 校准透镜实时折射为本地电脑代码实证拓扑'
        }
      >
        <defs>
          <clipPath id={clipId}>
            <rect x="0" y="0" width="232" height="192" rx="14" transform={atomicLensTransform} />
          </clipPath>
          <pattern id={gridId} width="18" height="18" patternUnits="userSpaceOnUse">
            <path
              d="M 18 0 L 0 0 0 18"
              fill="none"
              stroke="var(--lens-grid)"
              strokeWidth="0.9"
            />
          </pattern>
        </defs>

        {/* Layer 1: Raw Fountain-Pen Tangled-Thought Sketch & 45deg Cross-Hatching */}
        <g opacity="0.9">
          <path
            d="M68 242 L92 218 M76 248 L104 220 M86 252 L114 224 M98 254 L122 230 M394 106 L418 82 M404 110 L430 84 M416 112 L438 90"
            stroke="var(--text-muted)"
            strokeWidth="1.05"
            strokeLinecap="round"
            opacity="0.58"
          />
          <path
            key={drawCycle}
            className="ib-ed-fountain-sketch"
            pathLength={1}
            vectorEffect="non-scaling-stroke"
            d="M 28 228 C 56 174, 40 116, 90 102 C 136 89, 150 160, 116 186 C 82 212, 72 144, 132 126 C 193 108, 176 56, 230 70 C 282 84, 222 180, 186 164 C 152 148, 210 98, 272 120 C 332 142, 302 228, 256 216 C 210 204, 266 146, 336 150 C 404 154, 386 88, 442 100 C 492 110, 470 190, 426 206 C 386 220, 432 258, 506 232"
            fill="none"
            stroke="var(--text-primary)"
            strokeWidth="1.65"
            strokeLinecap="round"
          />
          <path
            d="M 42 236 C 70 198, 94 226, 136 202 M 360 240 C 390 228, 416 250, 454 230"
            fill="none"
            stroke="var(--text-muted)"
            strokeWidth="1.1"
            strokeDasharray="3 4"
            strokeLinecap="round"
          />
          <path
            d="M 60 60 L 114 46 L 84 82 L 78 67 Z M 78 67 L 114 46"
            fill="none"
            stroke="var(--text-primary)"
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
        </g>

        {/* Layer 2: Refracted Crisp Engineered Circuit inside Tilted -4deg Calibration Lens */}
        <g clipPath={`url(#${clipId})`}>
          <rect x="-80" y="-80" width="700" height="520" fill="var(--lens-bg)" />
          <rect x="-80" y="-80" width="700" height="520" fill={`url(#${gridId})`} />

          <path
            d="M 36 162 L 160 162 L 208 110 L 352 110 L 400 162 L 512 162"
            fill="none"
            stroke="var(--text-accent)"
            strokeWidth="2.25"
            strokeLinejoin="round"
          />
          <path
            d="M 160 162 L 208 214 L 352 214 L 400 162"
            fill="none"
            stroke="var(--text-seal)"
            strokeWidth="1.85"
            strokeDasharray="5 3"
            strokeLinejoin="round"
          />

          <g>
            <rect
              x="188"
              y="92"
              width="148"
              height="34"
              rx="6"
              fill="var(--bg-surface)"
              stroke="var(--text-accent)"
              strokeWidth="1.45"
            />
            <text
              x="200"
              y="113"
              fill="var(--text-primary)"
              fontFamily="var(--font-mono)"
              fontSize="11.5"
              fontWeight="600"
            >
              {english ? 'Code Evidence ✓' : '源码行号实证 ✓'}
            </text>

            <rect
              x="82"
              y="145"
              width="118"
              height="32"
              rx="6"
              fill="var(--bg-surface)"
              stroke="var(--text-online)"
              strokeWidth="1.4"
            />
            <text
              x="92"
              y="165"
              fill="var(--text-online)"
              fontFamily="var(--font-mono)"
              fontSize="11"
              fontWeight="600"
            >
              {english ? 'Outbound WSS' : '本机出站隧道'}
            </text>

            <rect
              x="194"
              y="196"
              width="142"
              height="34"
              rx="6"
              fill="var(--bg-surface)"
              stroke="var(--text-seal)"
              strokeWidth="1.45"
            />
            <text
              x="206"
              y="217"
              fill="var(--text-seal)"
              fontFamily="var(--font-mono)"
              fontSize="11.5"
              fontWeight="600"
            >
              {english ? 'Blind Retest' : '隔天盲测复核'}
            </text>

            <circle cx="160" cy="162" r="4.8" fill="var(--text-online)" />
            <circle cx="400" cy="162" r="4.8" fill="var(--text-accent)" />
          </g>
        </g>

        {/* Layer 3: Single Atomic Transform Frame Group + Vernier Ruler Ticks */}
        <g transform={atomicLensTransform} data-testid="ib-calibration-lens-frame">
          <rect
            x="0"
            y="0"
            width="232"
            height="192"
            rx="14"
            fill="none"
            stroke="var(--text-primary)"
            strokeWidth="1.7"
          />
          <path
            d="M22 0 V-6 M42 0 V-4 M62 0 V-6 M82 0 V-4 M102 0 V-8 M122 0 V-4 M142 0 V-6 M162 0 V-4 M182 0 V-6 M202 0 V-4"
            stroke="var(--text-accent)"
            strokeWidth="1.3"
            strokeLinecap="round"
          />
          <text
            x="12"
            y="178"
            fill="var(--text-accent)"
            fontFamily="var(--font-mono)"
            fontSize="10.5"
            fontWeight="500"
          >
            SOURCE CALIBRATION LENS
          </text>
        </g>
      </svg>
    </div>
  );
}

export function ManuscriptCornerMarks() {
  return (
    <div className="ib-ed-manuscript-corners" aria-hidden="true">
      <span className="ib-ed-corner is-tl" />
      <span className="ib-ed-corner is-tr" />
      <span className="ib-ed-corner is-bl" />
      <span className="ib-ed-corner is-br" />
    </div>
  );
}

export function SpotDoodleNotebook() {
  return (
    <svg width="64" height="64" viewBox="0 0 76 76" fill="none" aria-hidden="true" className="ib-ed-doodle">
      <path
        d="M12 22 C22 19, 32 21, 38 25 C44 21, 54 19, 64 22 V56 C54 53, 44 55, 38 59 C32 55, 22 53, 12 56 Z"
        stroke="var(--text-primary)"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <path d="M38 25 V59" stroke="var(--text-primary)" strokeWidth="1.3" />
      <path
        d="M18 31 H32 M18 38 H30 M18 45 H33 M44 32 H58 M44 39 H55"
        stroke="var(--text-muted)"
        strokeWidth="1.2"
        strokeLinecap="round"
      />
      <path
        d="M46 52 L63 14 L67 17 L52 54 L45 58 Z"
        fill="var(--bg-paper)"
        stroke="var(--text-seal)"
        strokeWidth="1.45"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function SpotDoodleKeySeal() {
  return (
    <svg width="64" height="64" viewBox="0 0 76 76" fill="none" aria-hidden="true" className="ib-ed-doodle">
      <circle cx="24" cy="28" r="11" stroke="var(--text-primary)" strokeWidth="1.7" />
      <circle cx="24" cy="28" r="4.5" stroke="var(--text-accent)" strokeWidth="1.2" />
      <path
        d="M34 33 L62 49 M54 44 L50 51 M60 48 L55 56"
        stroke="var(--text-primary)"
        strokeWidth="1.75"
        strokeLinecap="round"
      />
      <path
        d="M48 16 C55 13, 63 18, 61 25 C59 32, 49 33, 45 26 C42 21, 44 17, 48 16 Z"
        fill="var(--text-seal)"
        opacity="0.18"
      />
      <circle cx="53" cy="23" r="6.5" stroke="var(--text-seal)" strokeWidth="1.4" strokeDasharray="8 2" />
    </svg>
  );
}

export function SpotDoodleTuningFork() {
  return (
    <svg width="64" height="64" viewBox="0 0 76 76" fill="none" aria-hidden="true" className="ib-ed-doodle">
      <path
        d="M16 20 C 10 29, 10 41, 16 50 M10 15 C 2 27, 2 43, 10 55 M60 20 C 66 29, 66 41, 60 50"
        stroke="var(--text-accent)"
        strokeWidth="1.3"
        strokeLinecap="round"
        strokeDasharray="4 3"
      />
      <path
        d="M29 14 V34 C29 41, 47 41, 47 34 V14 M38 40 V64 M33 64 H43"
        stroke="var(--text-primary)"
        strokeWidth="1.75"
        strokeLinecap="round"
      />
      <path d="M31 20 L34 17 M45 24 L48 21 M36 52 L40 48" stroke="var(--text-muted)" strokeWidth="1" />
      <circle cx="38" cy="14" r="2.5" fill="var(--text-seal)" />
    </svg>
  );
}

export function EdgeCloudArchDiagram({ english = false }: { english?: boolean }) {
  return (
    <div className="ib-docs-diagram-frame">
      <svg
        viewBox="0 0 760 206"
        className="ib-docs-arch-svg"
        role="img"
        aria-label={
          english
            ? '2C2G Pocket Cloud and Local Computer Outbound WebSocket Architecture'
            : '2C2G 随身云与本地电脑出站 WebSocket 端云协同架构图'
        }
      >
        {/* Left: Mobile / Web Client */}
        <rect
          x="14"
          y="34"
          width="196"
          height="138"
          rx="12"
          fill="var(--bg-surface)"
          stroke="var(--border-hairline)"
          strokeWidth="1.4"
        />
        <text x="30" y="62" fill="var(--text-accent)" fontFamily="var(--font-mono)" fontSize="11" fontWeight="600">
          CLIENT · WEB &amp; 390px MOBILE
        </text>
        <text x="30" y="88" fill="var(--text-primary)" fontFamily="var(--font-serif)" fontSize="15" fontWeight="600">
          {english ? 'Anywhere Voice Study' : '通勤手机 / 桌面浏览器'}
        </text>
        <text x="30" y="114" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• 80% Feynman Voice Loop' : '• 80% 费曼语音伴学台'}
        </text>
        <text x="30" y="134" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• 20% Full-Screen Mock' : '• 20% 严肃全屏语音模拟'}
        </text>
        <text x="30" y="154" fill="var(--text-seal)" fontFamily="var(--font-mono)" fontSize="11">
          {english ? '• Mobile Ask Approval' : '• 跨端 Ask 读写秒批'}
        </text>

        {/* Center: 2C2G Cloud */}
        <rect
          x="276"
          y="24"
          width="210"
          height="158"
          rx="12"
          fill="var(--stage-sand)"
          stroke="var(--text-primary)"
          strokeWidth="1.45"
        />
        <text x="294" y="52" fill="var(--text-seal)" fontFamily="var(--font-mono)" fontSize="11" fontWeight="600">
          2C2G CLOUD · ZERO CODE CLONE
        </text>
        <text x="294" y="78" fill="var(--text-primary)" fontFamily="var(--font-serif)" fontSize="15" fontWeight="600">
          {english ? 'Lightweight Brain Hub' : '2C2G 极简随身云中枢'}
        </text>
        <text x="294" y="104" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• 3-Tier Redacted Memory' : '• 脱敏三层记忆与题库排程'}
        </text>
        <text x="294" y="124" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• Constant Tool Prefix' : '• 固定工具前缀保缓存复用'}
        </text>
        <text x="294" y="144" fill="var(--text-online)" fontFamily="var(--font-mono)" fontSize="11">
          {english ? '• Thick Card Fallback' : '• 离线无缝降级厚证据包'}
        </text>
        <text x="294" y="165" fill="var(--text-muted)" fontFamily="var(--font-mono)" fontSize="10.5">
          0 Bytes Private Repo Stored
        </text>

        {/* Right: Home Desktop Edge Daemon */}
        <rect
          x="550"
          y="34"
          width="196"
          height="138"
          rx="12"
          fill="var(--bg-surface)"
          stroke="var(--text-online)"
          strokeWidth="1.5"
        />
        <text x="566" y="62" fill="var(--text-online)" fontFamily="var(--font-mono)" fontSize="11" fontWeight="600">
          HOME EDGE · ZERO DOCKER
        </text>
        <text x="566" y="88" fill="var(--text-primary)" fontFamily="var(--font-serif)" fontSize="15" fontWeight="600">
          {english ? 'Local Computer Daemon' : '本地电脑常驻守护进程'}
        </text>
        <text x="566" y="114" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• 100k+ LOC & 1GB Docs' : '• 10w+ 行代码 & 1GB 大资料'}
        </text>
        <text x="566" y="134" fill="var(--text-secondary)" fontFamily="var(--font-sans)" fontSize="12">
          {english ? '• Read-Only Local Slices' : '• 本地脱敏代码与文档切片'}
        </text>
        <text x="566" y="154" fill="var(--text-seal)" fontFamily="var(--font-mono)" fontSize="11">
          {english ? '• Hardcoded Secret Shield' : '• 硬编码封死 ~/.ssh 与 .env'}
        </text>

        {/* Connectors */}
        <path d="M212 94 H274" stroke="var(--text-accent)" strokeWidth="1.6" strokeLinecap="round" />
        <path d="M274 114 H212" stroke="var(--text-muted)" strokeWidth="1.3" strokeDasharray="4 3" />
        <text x="220" y="86" fill="var(--text-accent)" fontFamily="var(--font-mono)" fontSize="10">
          HTTPS / TTS
        </text>

        <path d="M548 92 H488" stroke="var(--text-online)" strokeWidth="1.8" strokeLinecap="round" />
        <path d="M488 116 H548" stroke="var(--text-seal)" strokeWidth="1.4" strokeDasharray="5 3" />
        <text x="492" y="83" fill="var(--text-online)" fontFamily="var(--font-mono)" fontSize="10" fontWeight="600">
          WSS Tunnel
        </text>
        <text x="492" y="132" fill="var(--text-muted)" fontFamily="var(--font-mono)" fontSize="9.5">
          outbound
        </text>
      </svg>

      {/* Mobile stacked representation (prevents horizontal clipping at 390px) */}
      <div className="ib-docs-arch-mobile" aria-hidden="true">
        <div className="ib-docs-arch-m-node">
          <span className="ib-docs-arch-m-kicker">CLIENT · WEB &amp; MOBILE</span>
          <strong>{english ? 'Anywhere Voice Study' : '通勤手机 / 桌面浏览器'}</strong>
          <span>{english ? 'Feynman voice drills · Mock exams · Cross-device approval' : '费曼语音伴学 · 严肃模拟考核 · 跨端读写确认'}</span>
        </div>
        <div className="ib-docs-arch-m-arrow">↕ HTTPS / TTS</div>
        <div className="ib-docs-arch-m-node is-center">
          <span className="ib-docs-arch-m-kicker">2C2G CLOUD · ZERO CODE CLONE</span>
          <strong>{english ? 'Lightweight Brain Hub' : '2C2G 极简随身云中枢'}</strong>
          <span>{english ? '3-tier redacted memory · Fixed tool prefix · Offline fallback' : '脱敏三层记忆与题库排程 · 固定工具前缀 · 离线降级厚证据包'}</span>
        </div>
        <div className="ib-docs-arch-m-arrow">↕ {english ? 'Encrypted Outbound WSS Tunnel' : '本机加密出站 WSS 隧道'}</div>
        <div className="ib-docs-arch-m-node is-edge">
          <span className="ib-docs-arch-m-kicker">HOME EDGE · ZERO DOCKER</span>
          <strong>{english ? 'Local Computer Daemon' : '本地电脑常驻守护进程'}</strong>
          <span>{english ? 'Large repos & docs stay local · Hardcoded ~/.ssh & .env shield' : '代码仓与大文档留在本地 · 硬编码阻断 ~/.ssh 与 .env'}</span>
        </div>
      </div>
    </div>
  );
}
