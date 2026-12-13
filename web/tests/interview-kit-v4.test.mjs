import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h, useState } from "react";
import { act, create } from "react-test-renderer";
import { BrandEmblem } from "../src/interview/kit/BrandEmblem.tsx";
import { ExamChronometer, formatChronometerTime } from "../src/interview/kit/ExamChronometer.tsx";
import { Icon } from "../src/interview/kit/Icon.tsx";
import { PrecisionStepper, VernierSlider } from "../src/interview/kit/PrecisionControls.tsx";
import {
  getTactileSoundEnabled,
  setTactileSoundEnabled,
  triggerTactile,
} from "../src/interview/kit/tactileFeedback.ts";
import {
  HardwareToggle,
  Keycap,
  LiquidSegmented,
  TactileButton,
} from "../src/interview/kit/TactileControls.tsx";
import {
  AIThinkingOrb,
  ConfirmDialog,
  ErrorBoundary,
  EvidenceGauge,
  HonestRadar,
  LiveWaveform,
  SkeletonCard,
  BrandEmblem as BarrelBrandEmblem,
  ExamChronometer as BarrelExamChronometer,
  HardwareToggle as BarrelHardwareToggle,
  Icon as BarrelIcon,
  Keycap as BarrelKeycap,
  LiquidSegmented as BarrelLiquidSegmented,
  TactileButton as BarrelTactileButton,
  formatChronometerTime as barrelFormatChronometerTime,
} from "../src/interview/kit/index.ts";

const TOKENS_CSS_PATH = new URL("../src/interview/styles/tokens-v4.css", import.meta.url);
const KIT_CSS_PATH = new URL("../src/interview/kit/kit.css", import.meta.url);
const INTERVIEW_WORKSPACE_PATH = new URL("../src/interview/InterviewWorkspace.tsx", import.meta.url);

function renderElement(element, options) {
  let view;
  act(() => {
    view = create(element, options);
  });
  return view;
}

function stripCssComments(css) {
  return css.replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");
}

function extractCssBlock(css, selectorHeader) {
  const escaped = selectorHeader.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([\\s\\S]*?)\\n\\}`));
  assert.ok(match, `Expected CSS block for selector "${selectorHeader}"`);
  return match[1];
}

function parseCustomProperties(block) {
  const props = new Map();
  const re = /(--[a-zA-Z0-9-]+)\s*:\s*([\s\S]*?);/g;
  let m;
  while ((m = re.exec(block)) !== null) {
    props.set(m[1], m[2].replace(/\s+/g, " ").trim());
  }
  return props;
}

function isThemeToken(name) {
  return !name.startsWith("--cp-font-") &&
    !name.startsWith("--cp-radius-") &&
    !name.startsWith("--cp-dur-") &&
    name !== "--cp-spring" &&
    name !== "--cp-ease-out";
}

test("tokens-v4.css defines Ceramic Light, Smoked Obsidian Dark parity, legacy --ia-* overrides, reduced motion, and zero CDN URLs", async () => {
  const rawCss = await readFile(TOKENS_CSS_PATH, "utf8");
  const css = stripCssComments(rawCss);

  // Zero external font/CDN URLs
  assert.equal(/https?:\/\//i.test(css), false, "Must not contain external http/https URLs");
  assert.equal(/@import\b/i.test(css), false, "Must not contain @import external resources");

  // Strictly scoped to .interview-app (no :root / html / body leakage)
  assert.equal(/(^|[\s,}])(:root|html|body)\b/m.test(css), false, "Must be strictly scoped to .interview-app");

  const lightBlock = extractCssBlock(css, ".interview-app");
  const darkBlock = extractCssBlock(css, '.interview-app[data-interview-theme="dark"]');
  const legacyBlock = extractCssBlock(css, '.interview-app,\n.interview-app[data-interview-theme="dark"]');

  const lightProps = parseCustomProperties(lightBlock);
  const darkProps = parseCustomProperties(darkBlock);
  const legacyProps = parseCustomProperties(legacyBlock);

  // Font stacks
  assert.match(
    lightProps.get("--cp-font-sans") ?? "",
    /^"PingFang SC", "Noto Sans SC", "Hiragino Sans GB", "Microsoft YaHei"/,
  );
  assert.match(lightProps.get("--cp-font-mono") ?? "", /^"JetBrains Mono", "Cascadia Mono"/);

  // Warm Xuan-Paper Light key optical tokens (100% opaque surface parity)
  for (const [token, expected] of [
    ["--cp-bg-canvas", "#f6f3ec"],
    ["--cp-bg-glass", "#fffefa"],
    ["--cp-bg-surface", "#faf8f3"],
    ["--cp-bg-elevated", "#fffefa"],
    ["--cp-bg-subtle", "#eae4d7"],
    ["--cp-bg-well", "#efece3"],
    ["--cp-bg-code", "#f3f1eb"],
    ["--cp-text-primary", "#1c1a17"],
    ["--cp-text-secondary", "#57524a"],
    ["--cp-text-muted", "#666057"],
    ["--cp-text-on-accent", "#fffefa"],
    ["--cp-text-code", "#1c1a17"],
    ["--cp-border-subtle", "rgba(28, 26, 23, 0.08)"],
    ["--cp-border-default", "#ddd7c8"],
    ["--cp-border-strong", "#c5bda9"],
    ["--cp-accent-solid", "#1c1a17"],
    ["--cp-accent-tint", "#e6eff2"],
    ["--cp-spring", "cubic-bezier(0.22, 1, 0.36, 1)"],
    ["--cp-dur-fast", "140ms"],
    ["--cp-dur-base", "220ms"],
    ["--cp-dur-slow", "380ms"],
  ]) {
    assert.equal((lightProps.get(token) ?? "").toLowerCase(), expected, `Warm Xuan-Paper Light mismatch for ${token}`);
  }

  assert.match(lightProps.get("--cp-bg-canvas-glow") ?? "", /radial-gradient\(/);

  // Dynamic dual-theme parity for every Light theme token
  const lightThemeTokens = [...lightProps.keys()].filter((k) => k.startsWith("--cp-") && isThemeToken(k));
  const darkThemeTokens = [...darkProps.keys()].filter((k) => k.startsWith("--cp-") && isThemeToken(k));
  assert.ok(lightThemeTokens.length > 30, "Expected full set of theme tokens");
  for (const token of lightThemeTokens) {
    assert.ok(darkProps.has(token), `Smoked Obsidian Dark missing parity token ${token}`);
  }
  for (const token of darkThemeTokens) {
    assert.ok(lightProps.has(token), `Ceramic Light missing parity token ${token}`);
  }

  // Smoked Obsidian Dark key tokens
  assert.match(darkBlock, /color-scheme:\s*dark;/);
  assert.match(lightProps.get("--cp-glass-blur") ?? "", /^blur\(28px\) saturate\(180%\)$/i);
  assert.match(darkProps.get("--cp-bg-canvas-glow") ?? "", /rgba\(20,\s*184,\s*166,\s*0\.08\)/);
  assert.match(lightBlock, /font-family:\s*var\(--cp-font-sans\);/);
  assert.match(lightBlock, /background-color:\s*var\(--cp-bg-canvas\);/);
  assert.match(lightBlock, /background-image:\s*var\(--cp-bg-canvas-glow\);/);
  assert.match(lightBlock, /color:\s*var\(--cp-text-primary\);/);

  for (const sourceGroup of ["repo", "ai", "user", "score"]) {
    for (const part of ["fg", "bg", "border"]) {
      const token = `--cp-source-${sourceGroup}-${part}`;
      assert.ok(lightProps.has(token), `Ceramic Light missing ${token}`);
      assert.ok(darkProps.has(token), `Smoked Obsidian Dark missing ${token}`);
    }
  }

  for (const [token, expected] of [
    ["--cp-bg-canvas", "#141311"],
    ["--cp-bg-glass", "#201e1a"],
    ["--cp-bg-surface", "#181714"],
    ["--cp-bg-elevated", "#201e1a"],
    ["--cp-bg-well", "#181714"],
    ["--cp-bg-code", "#0d0d12"],
    ["--cp-border-subtle", "rgba(242, 239, 233, 0.07)"],
    ["--cp-rim-highlight", "inset 0 1px 0 rgba(255, 255, 255, 0.06)"],
    ["--cp-accent-solid", "#f2efe9"],
    ["--cp-accent-text", "#7ab0c7"],
    ["--cp-glass-blur", "blur(32px) saturate(160%)"],
  ]) {
    assert.equal((darkProps.get(token) ?? "").toLowerCase(), expected, `Pine-Soot Chalk Dark mismatch for ${token}`);
  }

  // Legacy --ia-* compatibility block applies to BOTH light and dark (specificity 0,2,0 in dark)
  assert.equal(legacyProps.get("--ia-surface"), "var(--cp-bg-elevated)");
  for (const legacy of [
    "--ia-bg",
    "--ia-surface",
    "--ia-ink",
    "--ia-muted",
    "--ia-line",
    "--ia-accent",
    "--ia-tint",
    "--ia-green",
    "--ia-mint",
    "--ia-amber",
    "--ia-sand",
  ]) {
    assert.match(legacyProps.get(legacy) ?? "", /^var\(--cp-[^)]+\)$/, `Legacy ${legacy} must map to var(--cp-*)`);
  }

  // Brand emblem legacy container reset + tabular utility
  assert.match(css, /\.interview-app\s+\.ia-brand\s*>\s*span\s*\{[\s\S]*background:\s*transparent;/);
  assert.match(
    css,
    /\.interview-app\s+\.cp-tabular\s*\{[\s\S]*font-family:\s*var\(--cp-font-mono\);[\s\S]*font-variant-numeric:\s*tabular-nums;/,
  );

  // Reduced motion scoped strictly to .interview-app with durations & delays zeroed
  const reducedMatch = css.match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*)\}\s*$/);
  assert.ok(reducedMatch, "Expected @media (prefers-reduced-motion: reduce) block");
  const reducedInner = reducedMatch[1];
  const reducedSelectorMatch = reducedInner.match(/([^{]+)\{([\s\S]*?)\}/);
  assert.ok(reducedSelectorMatch, "Expected inner rule inside reduced motion media query");
  const selectors = reducedSelectorMatch[1]
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  assert.ok(selectors.length > 0 && selectors.every((s) => s.startsWith(".interview-app")));
  const reducedBody = reducedSelectorMatch[2];
  assert.match(reducedBody, /animation-duration:\s*0\.01ms\s*!important;/);
  assert.match(reducedBody, /animation-delay:\s*0ms\s*!important;/);
  assert.match(reducedBody, /transition-duration:\s*0\.01ms\s*!important;/);
  assert.match(reducedBody, /transition-delay:\s*0ms\s*!important;/);
});

test("BrandEmblem renders continuous-corner squircle SVG with sanitized unique gradient IDs", () => {
  const view = renderElement(
    h("div", null, h(BrandEmblem), h(BrandEmblem, { size: 48, className: "custom-brand" })),
  );
  try {
    const svgs = view.root.findAllByProps({ "data-testid": "cp-brand-emblem" });
    assert.equal(svgs.length, 2);

    const [defaultSvg, customSvg] = svgs;
    assert.equal(defaultSvg.type, "svg");
    assert.equal(defaultSvg.props.width, 32);
    assert.equal(defaultSvg.props.height, 32);
    assert.equal(defaultSvg.props.viewBox, "0 0 36 36");
    assert.equal(defaultSvg.props["aria-hidden"], "true");

    assert.equal(customSvg.props.width, 48);
    assert.equal(customSvg.props.height, 48);
    assert.match(customSvg.props.className, /custom-brand/);

    const gradIds = svgs.map((svg) => {
      const grad = svg.findByType("linearGradient");
      const id = grad.props.id;
      assert.match(id, /^[a-zA-Z0-9_-]+$/, `Gradient ID "${id}" must be sanitized without colons`);
      const stops = grad.findAllByType("stop");
      assert.ok(stops.some((s) => s.props.stopColor === "#2A5568"));
      assert.ok(stops.some((s) => s.props.stopColor === "#1C1A17"));

      const squircle = svg.findAllByType("path").find((p) => p.props.stroke === `url(#${id})`);
      assert.ok(squircle, "Expected monoline compass squircle path referencing gradient");
      assert.ok(svg.findAllByType("polygon").length >= 1, "Expected navigation compass polygon");
      assert.ok(svg.findAllByType("circle").length >= 1, "Expected centered cinnabar calibration dot");
      return id;
    });

    assert.notEqual(gradIds[0], gradIds[1], "Separate BrandEmblem instances must get distinct gradient IDs");
  } finally {
    act(() => view.unmount());
  }
});

const REQUIRED_ICON_NAMES = [
  "alert",
  "arrow-left",
  "arrow-right",
  "arrow-up",
  "audio",
  "bookmark",
  "book",
  "brain",
  "check",
  "chevron",
  "chevron-left",
  "chevron-right",
  "clipboard",
  "clock",
  "code",
  "model",
  "file",
  "filter",
  "folder",
  "git-branch",
  "headphones",
  "history",
  "grid",
  "menu",
  "chat",
  "moon",
  "panel",
  "panel-right",
  "paperclip",
  "pause",
  "play",
  "plus",
  "search",
  "send",
  "settings",
  "sliders",
  "sparkles",
  "sun",
  "table",
  "target",
  "user",
  "close",
  "chart",
  "memory",
];

test("Icon renders all semantic names via lucide-react with uniform 1.5 strokeWidth, geometry children, and custom size", () => {
  for (const name of REQUIRED_ICON_NAMES) {
    const view = renderElement(h(Icon, { name, size: 20, className: `icon-${name}` }));
    try {
      const svg = view.root.findByType("svg");
      assert.equal(svg.props["aria-hidden"], "true", `${name} must have aria-hidden="true"`);
      assert.equal(svg.props.width, 20, `${name} width must match size`);
      assert.equal(svg.props.height, 20, `${name} height must match size`);
      assert.equal(svg.props.strokeWidth, 1.5, `${name} strokeWidth must be 1.5`);
      assert.match(svg.props.className, new RegExp(`icon-${name}`));
      assert.ok(svg.children.length > 0, `${name} must render SVG geometry children`);
    } finally {
      act(() => view.unmount());
    }
  }

  const defaultView = renderElement(h(Icon, { name: "search" }));
  try {
    const defaultSvg = defaultView.root.findByType("svg");
    assert.equal(defaultSvg.props.width, 18);
    assert.equal(defaultSvg.props.height, 18);
    assert.equal(defaultSvg.props.strokeWidth, 1.5);
    assert.ok(defaultSvg.children.length > 0);
  } finally {
    act(() => defaultView.unmount());
  }
});

function hasClass(node, token) {
  const cls = String(node?.props?.className ?? "");
  return cls.split(/\s+/).includes(token);
}

test("Keycap and TactileButton render variants, sizes, a11y attributes, leadingIcon, and shortcut keycap", () => {
  const view = renderElement(
    h(
      "div",
      null,
      h(Keycap, { className: "extra-key" }, "⌘K"),
      h(TactileButton, null, "Default"),
      h(
        TactileButton,
        {
          variant: "primary",
          size: "sm",
          shortcut: "Enter",
          leadingIcon: h("span", { "data-testid": "lead-icon" }, "*"),
          className: "extra-btn",
        },
        "Submit",
      ),
      h(TactileButton, { variant: "ghost", "aria-label": "Icon only", leadingIcon: "+" }),
      h(TactileButton, { variant: "danger", shortcut: "Del", "aria-keyshortcuts": "Backspace" }, "Delete"),
    ),
  );
  try {
    const keycaps = view.root.findAllByType("kbd");
    assert.equal(keycaps.length, 3);
    assert.ok(hasClass(keycaps[0], "cp-keycap"));
    assert.ok(hasClass(keycaps[0], "cp-tabular"));
    assert.ok(hasClass(keycaps[0], "extra-key"));
    assert.equal(keycaps[0].children.join(""), "⌘K");

    const buttons = view.root.findAllByType("button");
    assert.equal(buttons.length, 4);

    assert.equal(buttons[0].props.type, "button");
    assert.equal(buttons[0].props["aria-keyshortcuts"], undefined);
    assert.ok(hasClass(buttons[0], "cp-btn"));
    assert.ok(hasClass(buttons[0], "cp-btn--secondary"));
    assert.ok(hasClass(buttons[0], "cp-btn--md"));

    assert.ok(hasClass(buttons[1], "cp-btn--primary"));
    assert.ok(hasClass(buttons[1], "cp-btn--sm"));
    assert.ok(hasClass(buttons[1], "extra-btn"));
    assert.equal(buttons[1].props["aria-keyshortcuts"], "Enter");
    const iconWrap = buttons[1].find((n) => hasClass(n, "cp-btn-icon"));
    assert.equal(iconWrap.props["aria-hidden"], "true");
    assert.ok(iconWrap.findByProps({ "data-testid": "lead-icon" }));
    const shortcutKbd = buttons[1].findByType("kbd");
    assert.ok(hasClass(shortcutKbd, "cp-btn-keycap"));
    assert.equal(shortcutKbd.props["aria-hidden"], "true");
    assert.equal(shortcutKbd.children.join(""), "Enter");

    assert.ok(hasClass(buttons[2], "cp-btn--ghost"));
    // No empty <span> wrapper when children == null
    assert.equal(
      buttons[2].findAllByType("span").filter((s) => !hasClass(s, "cp-btn-icon")).length,
      0,
    );

    assert.ok(hasClass(buttons[3], "cp-btn--danger"));
    assert.equal(buttons[3].props["aria-keyshortcuts"], "Backspace");
  } finally {
    act(() => view.unmount());
  }
});

test("HardwareToggle supports stateful toggling and honors disabled guard", () => {
  function Harness({ disabled = false }) {
    const [checked, setChecked] = useState(false);
    return h(HardwareToggle, {
      id: "hw-sound",
      label: "Sound feedback",
      checked,
      onChange: setChecked,
      disabled,
    });
  }

  const view = renderElement(h(Harness));
  try {
    const toggle = () => view.root.findByType("button");
    assert.equal(toggle().props.id, "hw-sound");
    assert.equal(toggle().props.role, "switch");
    assert.equal(toggle().props["aria-checked"], false);
    assert.equal(toggle().props["aria-label"], "Sound feedback");
    assert.equal(hasClass(toggle(), "cp-hw-toggle"), true);
    assert.equal(hasClass(toggle(), "is-on"), false);

    assert.ok(toggle().find((n) => hasClass(n, "cp-hw-toggle-track")));
    assert.ok(toggle().find((n) => hasClass(n, "cp-hw-toggle-led")));
    assert.ok(toggle().find((n) => hasClass(n, "cp-hw-toggle-thumb")));

    act(() => toggle().props.onClick());
    assert.equal(toggle().props["aria-checked"], true);
    assert.equal(hasClass(toggle(), "is-on"), true);

    act(() => toggle().props.onClick());
    assert.equal(toggle().props["aria-checked"], false);
    assert.equal(hasClass(toggle(), "is-on"), false);
  } finally {
    act(() => view.unmount());
  }

  const disabledView = renderElement(h(Harness, { disabled: true }));
  try {
    const btn = disabledView.root.findByType("button");
    assert.equal(btn.props.disabled, true);
    act(() => btn.props.onClick());
    assert.equal(btn.props["aria-checked"], false);
  } finally {
    act(() => disabledView.unmount());
  }
});

test("LiquidSegmented supports stateful clicks, focus transfer, keyboard wrap/jump, unmatched value, and empty options guard", () => {
  const options = [
    { value: "practice", label: "Practice", badge: "12" },
    { value: "exam", label: "Exam" },
    { value: "review", label: "Review" },
  ];

  const changeCalls = [];
  const focusCalls = [];

  function Harness() {
    const [mode, setMode] = useState("practice");
    return h(LiquidSegmented, {
      value: mode,
      options,
      onChange: (next) => {
        changeCalls.push(next);
        setMode(next);
      },
      ariaLabel: "Study mode",
      size: "sm",
    });
  }

  const view = renderElement(h(Harness), {
    createNodeMock(element) {
      if (element.type === "button" && element.props?.role === "radio") {
        const label = element.props?.children?.[0]?.props?.children;
        return {
          focus() {
            focusCalls.push(label);
          },
        };
      }
      return null;
    },
  });
  try {
    const group = view.root.findByProps({ role: "radiogroup" });
    assert.equal(group.props["aria-label"], "Study mode");
    assert.ok(hasClass(group, "cp-segmented"));
    assert.ok(hasClass(group, "cp-segmented--sm"));
    assert.equal(group.props.style.gridTemplateColumns, "repeat(3, minmax(0, 1fr))");

    const badge = group.find((n) => hasClass(n, "cp-segmented-badge"));
    assert.ok(hasClass(badge, "cp-tabular"));
    assert.equal(badge.children.join(""), "12");

    const thumb = () => view.root.find((n) => hasClass(n, "cp-segmented-thumb"));
    assert.equal(thumb().props.style.width, "calc((100% - var(--cp-segmented-pad, 4px) * 2) / 3)");
    assert.equal(thumb().props.style.transform, "translateX(0%)");

    const radios = () => view.root.findAllByProps({ role: "radio" });
    assert.equal(radios().length, 3);
    assert.equal(radios()[0].props["aria-checked"], true);
    assert.equal(radios()[0].props.tabIndex, 0);
    assert.equal(radios()[1].props["aria-checked"], false);
    assert.equal(radios()[1].props.tabIndex, -1);

    // Clicking already-selected option does not re-emit onChange
    act(() => radios()[0].props.onClick());
    assert.equal(changeCalls.length, 0);

    // Click second option
    act(() => radios()[1].props.onClick());
    assert.deepEqual(changeCalls, ["exam"]);
    assert.equal(radios()[1].props["aria-checked"], true);
    assert.equal(radios()[1].props.tabIndex, 0);
    assert.equal(thumb().props.style.transform, "translateX(100%)");

    // Unrelated key is ignored without preventDefault or onChange
    let unrelatedPrevented = false;
    act(() =>
      radios()[1].props.onKeyDown({
        key: "Enter",
        preventDefault() {
          unrelatedPrevented = true;
        },
      }),
    );
    assert.equal(unrelatedPrevented, false);
    assert.deepEqual(changeCalls, ["exam"]);

    // ArrowDown -> third (with preventDefault & focus transfer)
    let arrowPrevented = false;
    act(() =>
      radios()[1].props.onKeyDown({
        key: "ArrowDown",
        preventDefault() {
          arrowPrevented = true;
        },
      }),
    );
    assert.equal(arrowPrevented, true);
    assert.equal(radios()[2].props["aria-checked"], true);
    assert.equal(thumb().props.style.transform, "translateX(200%)");
    assert.deepEqual(focusCalls.slice(-1), ["Review"]);

    // ArrowRight wraps to first
    act(() => radios()[2].props.onKeyDown({ key: "ArrowRight", preventDefault() {} }));
    assert.equal(radios()[0].props["aria-checked"], true);
    assert.equal(thumb().props.style.transform, "translateX(0%)");
    assert.deepEqual(focusCalls.slice(-1), ["Practice"]);

    // ArrowUp wraps to last
    act(() => radios()[0].props.onKeyDown({ key: "ArrowUp", preventDefault() {} }));
    assert.equal(radios()[2].props["aria-checked"], true);
    assert.deepEqual(focusCalls.slice(-1), ["Review"]);

    // ArrowLeft -> second
    act(() => radios()[2].props.onKeyDown({ key: "ArrowLeft", preventDefault() {} }));
    assert.equal(radios()[1].props["aria-checked"], true);
    assert.deepEqual(focusCalls.slice(-1), ["Exam"]);

    // Home and End
    act(() => radios()[1].props.onKeyDown({ key: "Home", preventDefault() {} }));
    assert.equal(radios()[0].props["aria-checked"], true);
    assert.deepEqual(focusCalls.slice(-1), ["Practice"]);
    act(() => radios()[0].props.onKeyDown({ key: "End", preventDefault() {} }));
    assert.equal(radios()[2].props["aria-checked"], true);
    assert.deepEqual(focusCalls.slice(-1), ["Review"]);
  } finally {
    act(() => view.unmount());
  }

  // Unmatched value hides thumb while keeping item 0 focusable via tabIndex=0
  const unmatchedView = renderElement(
    h(LiquidSegmented, {
      value: "unknown",
      options,
      onChange() {},
      ariaLabel: "Unmatched",
    }),
  );
  try {
    assert.equal(
      unmatchedView.root.findAll((n) => hasClass(n, "cp-segmented-thumb")).length,
      0,
    );
    const radios = unmatchedView.root.findAllByProps({ role: "radio" });
    assert.equal(radios[0].props.tabIndex, 0);
    assert.equal(radios[0].props["aria-checked"], false);
    assert.equal(radios[1].props.tabIndex, -1);
  } finally {
    act(() => unmatchedView.unmount());
  }

  const emptyView = renderElement(
    h(LiquidSegmented, {
      value: "",
      options: [],
      onChange() {},
      ariaLabel: "Empty",
    }),
  );
  try {
    const group = emptyView.root.findByProps({ role: "radiogroup" });
    assert.equal(group.findAllByProps({ role: "radio" }).length, 0);
  } finally {
    act(() => emptyView.unmount());
  }
});

test("ExamChronometer formats time, renders exact 60 ticks, warning boundary, clamping, and distinct gradient IDs", () => {
  assert.equal(formatChronometerTime(1308), "21:48");
  assert.equal(formatChronometerTime(0), "00:00");
  assert.equal(formatChronometerTime(-12), "00:00");
  assert.equal(formatChronometerTime(Number.NaN), "00:00");
  assert.equal(formatChronometerTime(65.9), "01:05");

  const view = renderElement(
    h(
      "div",
      null,
      h(ExamChronometer, {
        remainingSeconds: 1308,
        totalSeconds: 1800,
        answeredCount: 3,
        totalQuestions: 10,
      }),
      h(ExamChronometer, {
        remainingSeconds: 180,
        totalSeconds: 1000,
        answeredCount: 8,
        totalQuestions: 10,
        label: "FINAL",
      }),
      h(ExamChronometer, {
        remainingSeconds: 200,
        totalSeconds: 1000,
        answeredCount: 5,
        totalQuestions: 10,
      }),
      h(ExamChronometer, {
        remainingSeconds: 201,
        totalSeconds: 1000,
        answeredCount: 5,
        totalQuestions: 10,
      }),
      h(ExamChronometer, {
        remainingSeconds: 0,
        totalSeconds: 1000,
        answeredCount: 10,
        totalQuestions: 10,
      }),
      h(ExamChronometer, {
        remainingSeconds: 2500,
        totalSeconds: 1000,
        answeredCount: 1,
        totalQuestions: 10,
        size: Number.NaN,
      }),
      h(ExamChronometer, {
        remainingSeconds: Number.NaN,
        totalSeconds: -10,
        answeredCount: 0,
        totalQuestions: 10,
      }),
    ),
  );
  try {
    const timers = view.root.findAllByProps({ role: "timer" });
    assert.equal(timers.length, 7);

    const [normal, warn18, warnExact20, nonWarn201, zeroTimer, clampedMax, nanResilient] = timers;
    assert.equal(normal.props["aria-live"], "off");
    assert.equal(normal.props["aria-label"], "REMAINING 21:48");
    assert.equal(normal.props["data-warning"], "false");
    assert.equal(hasClass(normal, "is-warning"), false);

    assert.equal(normal.find((n) => hasClass(n, "cp-chrono-label")).children.join(""), "REMAINING");
    const timeEl = normal.find((n) => hasClass(n, "cp-chrono-time"));
    assert.ok(hasClass(timeEl, "cp-tabular"));
    assert.equal(timeEl.children.join(""), "21:48");
    const ansEl = normal.find((n) => hasClass(n, "cp-chrono-answered"));
    assert.ok(hasClass(ansEl, "cp-tabular"));
    assert.equal(ansEl.children.join(""), "3 / 10");

    const normalSvg = normal.findByType("svg");
    assert.equal(normalSvg.props.viewBox, "0 0 192 192");
    const ticks = normalSvg.findAll((n) => hasClass(n, "cp-chrono-tick"));
    assert.equal(ticks.length, 60);
    assert.equal(ticks.filter((t) => hasClass(t, "is-major")).length, 12);

    // 0.18 warning -> 11 active ticks
    assert.equal(warn18.props["aria-label"], "FINAL 03:00");
    assert.equal(warn18.props["data-warning"], "true");
    assert.equal(hasClass(warn18, "is-warning"), true);
    assert.equal(
      warn18.findAll((n) => hasClass(n, "cp-chrono-tick") && hasClass(n, "is-active")).length,
      11,
    );

    // Exact 0.2 boundary -> data-warning="true" and 12 active ticks
    assert.equal(warnExact20.props["data-warning"], "true");
    assert.equal(
      warnExact20.findAll((n) => hasClass(n, "cp-chrono-tick") && hasClass(n, "is-active")).length,
      12,
    );

    // Just above 0.2 (201/1000) -> data-warning="false"
    assert.equal(nonWarn201.props["data-warning"], "false");

    // 00:00 renders 0 active ticks and strokeOpacity === 0
    assert.equal(
      zeroTimer.findAll((n) => hasClass(n, "cp-chrono-tick") && hasClass(n, "is-active")).length,
      0,
    );
    assert.equal(
      zeroTimer.find((n) => hasClass(n, "cp-chrono-progress")).props.strokeOpacity,
      0,
    );

    // remainingSeconds > totalSeconds clamps to 60 active ticks, NaN size falls back to 176
    assert.equal(
      clampedMax.findAll((n) => hasClass(n, "cp-chrono-tick") && hasClass(n, "is-active")).length,
      60,
    );
    assert.equal(clampedMax.props.style.width, 176);

    // NaN remaining & <= 0 totalSeconds resilience
    assert.equal(nanResilient.props["aria-label"], "REMAINING 00:00");
    assert.equal(nanResilient.props["data-warning"], "true");
    assert.equal(
      nanResilient.find((n) => hasClass(n, "cp-chrono-progress")).props.strokeOpacity,
      0,
    );

    const gradIds = timers.map((timer) => {
      const grad = timer.findByType("radialGradient");
      assert.match(grad.props.id, /^[a-zA-Z0-9_-]+$/);
      const stops = grad.findAllByType("stop");
      assert.ok(stops.some((s) => s.props.stopColor === "var(--bg-surface, #FFFEFA)"));
      assert.ok(stops.some((s) => s.props.stopColor === "var(--bg-canvas, #FAF8F3)"));
      return grad.props.id;
    });
    assert.equal(new Set(gradIds).size, gradIds.length);
  } finally {
    act(() => view.unmount());
  }
});

test("kit/index.ts re-exports all Unit A-C symbols", () => {
  assert.equal(BarrelBrandEmblem, BrandEmblem);
  assert.equal(BarrelIcon, Icon);
  assert.equal(BarrelKeycap, Keycap);
  assert.equal(BarrelTactileButton, TactileButton);
  assert.equal(BarrelHardwareToggle, HardwareToggle);
  assert.equal(BarrelLiquidSegmented, LiquidSegmented);
  assert.equal(BarrelExamChronometer, ExamChronometer);
  assert.equal(barrelFormatChronometerTime, formatChronometerTime);
  assert.equal(typeof EvidenceGauge, "function");
  assert.equal(typeof HonestRadar, "function");
  assert.equal(typeof AIThinkingOrb, "function");
  assert.equal(typeof LiveWaveform, "function");
  assert.equal(typeof SkeletonCard, "function");
  assert.equal(typeof ConfirmDialog, "function");
  assert.equal(typeof ErrorBoundary, "function");
});

test("EvidenceGauge strictly separates UNKNOWN from 0 and handles count=4, count=1, count=0, negative/NaN target & current, and ARIA", () => {
  const fourDomains = [
    { key: "rag", name: "RAG 架构", current: 4.9, target: 5 },
    { key: "eval", name: "评测体系", current: 3.6, target: 5 },
    { key: "agent", name: "Agent 编排", current: 1.5, target: 5 },
    { key: "sec", name: "安全治理", current: null, target: 5, status: "UNKNOWN" },
  ];
  const view4 = renderElement(h(EvidenceGauge, { domains: fourDomains }));
  try {
    const wrapper = view4.root.find((n) => hasClass(n, "cp-evidence-gauge"));
    assert.equal(wrapper.props.role, "img");
    assert.equal(wrapper.props["aria-label"], "已实证能力域 3 / 4");
    const center = view4.root.find((n) => hasClass(n, "cp-gauge-center"));
    assert.equal(center.props["aria-hidden"], "true");

    const svg = view4.root.findByType("svg");
    assert.equal(svg.props.viewBox, "0 0 168 168");
    assert.equal(svg.props.width, 156);
    assert.equal(svg.props.height, 156);
    assert.ok(view4.root.find((n) => n.type === "circle" && hasClass(n, "cp-gauge-inner-ring")));

    const paths = view4.root.findAll((n) => n.type === "path" && hasClass(n, "cp-gauge-arc"));
    assert.equal(paths.length, 4);
    assert.deepEqual(
      paths.map((p) => p.props["data-status"]),
      ["PASS", "PARTIAL", "GAP", "UNKNOWN"],
    );
    for (const p of paths) {
      assert.equal(p.props.d.includes("NaN"), false);
    }

    const ratio = view4.root.find((n) => hasClass(n, "cp-gauge-ratio"));
    assert.ok(hasClass(ratio, "cp-tabular"));
    assert.equal(ratio.children.join(""), "3 / 4");
    assert.equal(
      view4.root.find((n) => hasClass(n, "cp-gauge-sub")).children.join(""),
      "已实证能力域",
    );
  } finally {
    act(() => view4.unmount());
  }

  // count = 1 renders <circle> (no degenerate 360deg path) and NaN/negative current is UNKNOWN
  const singleView = renderElement(
    h(EvidenceGauge, {
      domains: [{ key: "only", name: "唯一域", current: Number.NaN, target: -3 }],
      size: 180,
      subtitle: "自定义副标题",
    }),
  );
  try {
    const arcs = singleView.root.findAll((n) => hasClass(n, "cp-gauge-arc"));
    assert.equal(arcs.length, 1);
    assert.equal(arcs[0].type, "circle");
    assert.equal(arcs[0].props["data-status"], "UNKNOWN");
    const title = arcs[0].findByType("title").children.join("");
    assert.equal(title.includes("NaN"), false);
    assert.equal(title.includes("-3"), false);
    assert.equal(singleView.root.findAllByType("path").length, 0);
    assert.equal(singleView.root.find((n) => hasClass(n, "cp-gauge-ratio")).children.join(""), "0 / 1");
    assert.equal(
      singleView.root.find((n) => hasClass(n, "cp-gauge-sub")).children.join(""),
      "自定义副标题",
    );
  } finally {
    act(() => singleView.unmount());
  }

  // count = 0 renders unknown circle and 0 / 0
  const emptyView = renderElement(h(EvidenceGauge, { domains: [], size: Number.NaN }));
  try {
    const svg = emptyView.root.findByType("svg");
    assert.equal(svg.props.width, 156);
    const arc = emptyView.root.find((n) => hasClass(n, "cp-gauge-arc"));
    assert.equal(arc.type, "circle");
    assert.equal(arc.props["data-status"], "UNKNOWN");
    assert.equal(emptyView.root.find((n) => hasClass(n, "cp-gauge-ratio")).children.join(""), "0 / 0");
  } finally {
    act(() => emptyView.unmount());
  }

  // Ratio thresholds (0.95/0.7), negative/non-finite current & target -> UNKNOWN (never false PASS), target===0 -> PASS
  const statusView = renderElement(
    h(EvidenceGauge, {
      domains: [
        { key: "a", name: "A", current: 0, target: 5 },
        { key: "b", name: "B", current: 1, target: 0 },
        { key: "c", name: "C", current: 4, target: 5, status: "UNKNOWN" },
        { key: "d", name: "D", current: 2, target: 5, status: "STRONG" },
        { key: "e", name: "E", current: -1, target: 5 },
        { key: "f", name: "F", current: 3, target: Number.NaN },
        { key: "g", name: "G", current: 3, target: -2 },
        { key: "h", name: "H", current: 0.95, target: 1 },
        { key: "i", name: "I", current: 0.7, target: 1 },
      ],
    }),
  );
  try {
    const paths = statusView.root.findAll((n) => n.type === "path" && hasClass(n, "cp-gauge-arc"));
    assert.deepEqual(
      paths.map((p) => p.props["data-status"]),
      ["GAP", "PASS", "UNKNOWN", "PASS", "UNKNOWN", "UNKNOWN", "UNKNOWN", "PASS", "PARTIAL"],
    );
    assert.equal(statusView.root.find((n) => hasClass(n, "cp-gauge-ratio")).children.join(""), "5 / 9");
    for (const p of paths) {
      const title = p.findByType("title").children.join("");
      assert.equal(title.includes("NaN"), false);
      assert.equal(title.includes("-1"), false);
      assert.equal(title.includes("-2"), false);
    }
  } finally {
    act(() => statusView.unmount());
  }
});

test("HonestRadar distinguishes role=group vs role=img, keeps observed polygon/edge, handles 0/1 measured & negative/NaN values, and supports hover + keyboard", () => {
  const emptyView = renderElement(
    h(HonestRadar, {
      domains: [
        { key: "a", name: "A", current: 3, target: 5 },
        { key: "b", name: "B", current: 4, target: 5 },
      ],
      emptyLabel: "至少需要 3 个能力域",
    }),
  );
  try {
    const p = emptyView.root.find((n) => n.type === "p" && hasClass(n, "cp-radar-empty"));
    assert.equal(p.children.join(""), "至少需要 3 个能力域");
  } finally {
    act(() => emptyView.unmount());
  }

  // Interactive mode: role="group", 4 domains with 1 null -> observed polygon across 3 measured vertices
  const selectedCalls = [];
  const partialDomains = [
    { key: "rag", name: "RAG", current: 4.2, target: 5 },
    { key: "eval", name: "评测", current: 0, target: 5 },
    { key: "ops", name: "运维", current: null, target: 4 },
    { key: "sys", name: "系统架构与高并发分布式设计能力", current: 4.5, target: 5 },
  ];
  const radarView = renderElement(
    h(HonestRadar, {
      domains: partialDomains,
      selectedKey: "rag",
      onSelectDomain: (d) => selectedCalls.push(d.key),
    }),
  );
  try {
    const svg = radarView.root.findByType("svg");
    assert.equal(svg.props.viewBox, "0 0 380 256");
    assert.equal(svg.props.role, "group");
    assert.ok(hasClass(svg, "cp-radar-svg"));
    assert.equal(svg.findAll((n) => hasClass(n, "cp-radar-grid")).length, 4);
    assert.equal(svg.findAll((n) => hasClass(n, "cp-radar-target")).length, 1);

    const observed = svg.findByProps({ "data-testid": "cp-radar-observed" });
    assert.equal(observed.type, "polygon");
    assert.ok(hasClass(observed, "cp-radar-observed"));
    assert.equal(observed.props.points.trim().split(/\s+/).length, 3);

    const opsSpoke = svg.findByProps({ "data-domain-key": "ops" });
    assert.equal(opsSpoke.props["data-unknown"], "true");
    assert.equal(opsSpoke.props["aria-pressed"], false);
    assert.ok(opsSpoke.find((n) => hasClass(n, "cp-radar-axis-unknown")));
    assert.ok(opsSpoke.find((n) => hasClass(n, "cp-radar-dot-unknown")));

    const evalSpoke = svg.findByProps({ "data-domain-key": "eval" });
    assert.equal(evalSpoke.props["data-unknown"], "false");

    const sysSpoke = svg.findByProps({ "data-domain-key": "sys" });
    assert.equal(sysSpoke.findByType("text").props.children, "系统架构与高并发分布式…");

    const ragSpoke = svg.findByProps({ "data-domain-key": "rag" });
    assert.equal(ragSpoke.props["data-unknown"], "false");
    assert.equal(ragSpoke.props.role, "button");
    assert.equal(ragSpoke.props.tabIndex, 0);
    assert.equal(ragSpoke.props["aria-pressed"], true);
    assert.ok(ragSpoke.find((n) => hasClass(n, "cp-radar-axis")));
    assert.ok(ragSpoke.find((n) => hasClass(n, "cp-radar-dot")));

    // Hover state toggles .is-hovered and dot radius
    act(() => evalSpoke.props.onMouseEnter());
    const hoveredEval = svg.findByProps({ "data-domain-key": "eval" });
    assert.ok(hasClass(hoveredEval, "is-hovered"));
    assert.equal(hoveredEval.find((n) => hasClass(n, "cp-radar-dot")).props.r, 5);
    act(() => hoveredEval.props.onMouseLeave());
    assert.equal(hasClass(svg.findByProps({ "data-domain-key": "eval" }), "is-hovered"), false);

    // Click and Enter / Space trigger onSelectDomain
    act(() => ragSpoke.props.onClick());
    let enterPrevented = false;
    act(() =>
      opsSpoke.props.onKeyDown({
        key: "Enter",
        preventDefault() {
          enterPrevented = true;
        },
      }),
    );
    let spacePrevented = false;
    act(() =>
      svg.findByProps({ "data-domain-key": "eval" }).props.onKeyDown({
        key: " ",
        preventDefault() {
          spacePrevented = true;
        },
      }),
    );
    assert.equal(enterPrevented, true);
    assert.equal(spacePrevented, true);
    assert.deepEqual(selectedCalls, ["rag", "ops", "eval"]);
  } finally {
    act(() => radarView.unmount());
  }

  // Interactive with selectedKey omitted -> aria-pressed stays undefined
  const noSelectedView = renderElement(
    h(HonestRadar, {
      domains: partialDomains,
      onSelectDomain() {},
    }),
  );
  try {
    const ragSpoke = noSelectedView.root.findByProps({ "data-domain-key": "rag" });
    assert.equal(ragSpoke.props["aria-pressed"], undefined);
  } finally {
    act(() => noSelectedView.unmount());
  }

  // Static mode (no onSelectDomain): role="img", 2 measured + negative/NaN current & target
  const twoMeasuredView = renderElement(
    h(HonestRadar, {
      domains: [
        { key: "d1", name: "D1", current: 3, target: 5 },
        { key: "d2", name: "D2", current: -2, target: Number.NaN },
        { key: "d3", name: "D3", current: 4, target: -4 },
        { key: "d4", name: "D4", current: Number.NaN, target: 5 },
      ],
    }),
  );
  try {
    const svg = twoMeasuredView.root.findByType("svg");
    assert.equal(svg.props.role, "img");
    const observedEdge = svg.findByProps({ "data-testid": "cp-radar-observed" });
    assert.equal(observedEdge.type, "line");
    assert.ok(hasClass(observedEdge, "cp-radar-observed-edge"));
    assert.equal(Number.isFinite(Number(observedEdge.props.x1)), true);
    assert.equal(Number.isFinite(Number(observedEdge.props.x2)), true);

    // Negative current treated as UNKNOWN; non-finite/negative targets sanitized to "—"
    const d2 = svg.findByProps({ "data-domain-key": "d2" });
    assert.equal(d2.props["data-unknown"], "true");
    assert.match(d2.findByType("title").children.join(""), /目标 —/);
    const d3 = svg.findByProps({ "data-domain-key": "d3" });
    assert.equal(d3.props["data-unknown"], "false");
    assert.match(d3.findByType("title").children.join(""), /4 \/ —/);
  } finally {
    act(() => twoMeasuredView.unmount());
  }

  // 0 and 1 measured domains render no cp-radar-observed element
  for (const currents of [
    [null, null, null],
    [3, null, null],
  ]) {
    const sparseView = renderElement(
      h(HonestRadar, {
        domains: currents.map((current, idx) => ({
          key: `s${idx}`,
          name: `S${idx}`,
          current,
          target: 5,
        })),
      }),
    );
    try {
      assert.equal(
        sparseView.root.findAllByProps({ "data-testid": "cp-radar-observed" }).length,
        0,
      );
    } finally {
      act(() => sparseView.unmount());
    }
  }
});

test("AIThinkingOrb, LiveWaveform, and SkeletonCard render expected status, fallback aria-label, bars, and clamped lines", () => {
  const view = renderElement(
    h(
      "div",
      null,
      h(AIThinkingOrb, { label: "正在检索证据", size: 24 }),
      h(AIThinkingOrb),
      h(LiveWaveform, { playing: false, bars: 24 }),
      h(LiveWaveform, { playing: true, bars: 99 }),
      h(SkeletonCard, { lines: 4 }),
    ),
  );
  try {
    const orbs = view.root.findAllByProps({ role: "status" });
    assert.equal(orbs.length, 2);
    assert.equal(orbs[0].props["aria-live"], "polite");
    assert.equal(orbs[0].props["aria-label"], undefined);
    assert.ok(hasClass(orbs[0], "cp-ai-orb-wrap"));
    const orb = orbs[0].find((n) => hasClass(n, "cp-ai-orb"));
    assert.equal(orb.props.style.width, 24);
    assert.equal(orb.props.style.height, 24);
    assert.equal(
      orbs[0].find((n) => hasClass(n, "cp-ai-orb-label")).children.join(""),
      "正在检索证据",
    );
    assert.equal(orbs[1].props["aria-label"], "思考中");

    const waves = view.root.findAll((n) => hasClass(n, "cp-waveform"));
    assert.equal(waves.length, 2);
    assert.equal(hasClass(waves[0], "is-playing"), false);
    assert.equal(waves[0].findAllByProps({ "data-wave-bar": "true" }).length, 24);
    assert.equal(hasClass(waves[1], "is-playing"), true);
    assert.equal(waves[1].findAllByProps({ "data-wave-bar": "true" }).length, 48);

    const card = view.root.find((n) => hasClass(n, "cp-skeleton-card"));
    assert.equal(card.props["aria-busy"], "true");
    assert.ok(card.find((n) => hasClass(n, "cp-skeleton-title")));
    const lines = card.findAllByProps({ "data-skeleton-line": "true" });
    assert.equal(lines.length, 4);
    assert.equal(lines[3].props.style.width, "64%");
  } finally {
    act(() => view.unmount());
  }
});

test("ConfirmDialog handles closed/open states, aria-describedby, backdrop/panel clicks, close button, Escape guards, listener cleanup, and focus restore", () => {
  const closedView = renderElement(
    h(ConfirmDialog, {
      open: false,
      title: "删除记录",
      onConfirm() {},
      onCancel() {},
    }),
  );
  try {
    assert.equal(closedView.toJSON(), null);
  } finally {
    act(() => closedView.unmount());
  }

  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const listeners = new Map();
  let removedEscCount = 0;
  let restoredFocusCount = 0;
  let panelFocusCount = 0;
  const previousActiveEl = {
    focus() {
      restoredFocusCount += 1;
    },
  };
  globalThis.document = {
    activeElement: previousActiveEl,
  };
  globalThis.window = {
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (type === "keydown" && listeners.get("keydown") === fn) {
        removedEscCount += 1;
        listeners.delete("keydown");
      }
    },
  };

  let confirmed = 0;
  let cancelled = 0;

  function DialogHarness({ initialOpen = true, danger = true, description = "此操作不可撤销" }) {
    const [isOpen, setIsOpen] = useState(initialOpen);
    return h(
      "div",
      null,
      h("button", { type: "button", "data-testid": "close-host", onClick: () => setIsOpen(false) }, "hide"),
      h(ConfirmDialog, {
        open: isOpen,
        title: "确认重置",
        description,
        confirmLabel: "继续重置",
        cancelLabel: "暂不",
        danger,
        onConfirm() {
          confirmed += 1;
        },
        onCancel() {
          cancelled += 1;
        },
      }),
    );
  }

  const openView = renderElement(h(DialogHarness), {
    createNodeMock(element) {
      if (element.type === "div" && element.props?.role === "dialog") {
        return {
          focus() {
            panelFocusCount += 1;
          },
          querySelectorAll() {
            return [];
          },
        };
      }
      return null;
    },
  });
  try {
    assert.equal(panelFocusCount, 1);
    const backdrop = openView.root.find((n) => hasClass(n, "cp-dialog-backdrop"));
    const dialog = openView.root.findByProps({ role: "dialog" });
    assert.equal(dialog.props["aria-modal"], "true");
    assert.ok(hasClass(dialog, "cp-dialog-panel"));
    const titleId = dialog.props["aria-labelledby"];
    const descId = dialog.props["aria-describedby"];
    assert.match(titleId, /^[a-zA-Z0-9_-]+$/);
    assert.match(descId, /^[a-zA-Z0-9_-]+$/);
    assert.equal(dialog.findByProps({ id: titleId }).children.join(""), "确认重置");
    assert.equal(dialog.findByProps({ id: descId }).children.join(""), "此操作不可撤销");

    const closeBtn = dialog.find((n) => hasClass(n, "cp-dialog-close"));
    assert.equal(closeBtn.props["aria-label"], "关闭");
    act(() => closeBtn.props.onClick());
    assert.equal(cancelled, 1);

    const confirmBtn = dialog.find((n) => hasClass(n, "cp-btn--danger"));
    const cancelBtn = dialog.find((n) => hasClass(n, "cp-btn--ghost"));
    act(() => confirmBtn.props.onClick());
    act(() => cancelBtn.props.onClick());
    assert.equal(confirmed, 1);
    assert.equal(cancelled, 2);

    // Clicking inside panel does not cancel
    let stopPropCalled = false;
    act(() =>
      dialog.props.onClick({
        stopPropagation() {
          stopPropCalled = true;
        },
      }),
    );
    assert.equal(stopPropCalled, true);
    assert.equal(cancelled, 2);

    // Mousedown inside panel followed by backdrop click does not cancel
    const fakeBackdropTarget = {};
    const fakeInnerTarget = {};
    act(() => backdrop.props.onMouseDown({ target: fakeInnerTarget, currentTarget: fakeBackdropTarget }));
    act(() => backdrop.props.onClick({ target: fakeBackdropTarget, currentTarget: fakeBackdropTarget }));
    assert.equal(cancelled, 2);

    // Matching mousedown + click on backdrop cancels
    act(() => backdrop.props.onMouseDown({ target: fakeBackdropTarget, currentTarget: fakeBackdropTarget }));
    act(() => backdrop.props.onClick({ target: fakeBackdropTarget, currentTarget: fakeBackdropTarget }));
    assert.equal(cancelled, 3);

    // Escape key handling & guards
    const keyHandler = listeners.get("keydown");
    assert.equal(typeof keyHandler, "function");
    act(() => keyHandler({ key: "Enter", preventDefault() {} }));
    assert.equal(cancelled, 3);
    act(() => keyHandler({ key: "Escape", isComposing: true, preventDefault() {} }));
    assert.equal(cancelled, 3);
    act(() => keyHandler({ key: "Escape", defaultPrevented: true, preventDefault() {} }));
    assert.equal(cancelled, 3);
    act(() => keyHandler({ key: "Escape", preventDefault() {} }));
    assert.equal(cancelled, 4);

    // Toggling open true -> false removes keydown listener and restores focus
    const hideBtn = openView.root.findByProps({ "data-testid": "close-host" });
    act(() => hideBtn.props.onClick());
    assert.equal(removedEscCount, 1);
    assert.equal(restoredFocusCount, 1);
    assert.equal(openView.root.findAllByProps({ role: "dialog" }).length, 0);
  } finally {
    act(() => openView.unmount());
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
  }

  // Non-danger primary variant and undefined description omits aria-describedby
  const primaryView = renderElement(
    h(ConfirmDialog, {
      open: true,
      title: "确认提交",
      danger: false,
      onConfirm() {},
      onCancel() {},
    }),
  );
  try {
    const dialog = primaryView.root.findByProps({ role: "dialog" });
    assert.equal(dialog.props["aria-describedby"], undefined);
    assert.ok(dialog.find((n) => hasClass(n, "cp-btn--primary")));
  } finally {
    act(() => primaryView.unmount());
  }
});

test("ErrorBoundary catches Error, blank Error, string, and falsy throws, renders role=alert, and resets cleanly", () => {
  let mode = "error";
  function FlakyChild() {
    if (mode === "error") throw new Error("模拟渲染异常");
    if (mode === "blank") throw new Error("   ");
    if (mode === "string") throw "boom";
    if (mode === "null") throw null;
    return h("span", { "data-testid": "recovered" }, "已恢复");
  }

  let resetCount = 0;
  const origConsoleError = console.error;
  console.error = () => {};
  const view = renderElement(
    h(
      ErrorBoundary,
      {
        title: "自定义异常标题",
        resetLabel: "重新加载",
        onReset() {
          resetCount += 1;
        },
      },
      h(FlakyChild),
    ),
  );
  try {
    const alert = () => view.root.findByProps({ role: "alert" });
    assert.ok(hasClass(alert(), "cp-error-boundary"));
    assert.equal(
      alert().find((n) => hasClass(n, "cp-error-boundary-title")).children.join(""),
      "自定义异常标题",
    );
    assert.equal(
      alert().find((n) => hasClass(n, "cp-error-boundary-message")).children.join(""),
      "模拟渲染异常",
    );

    const retryBtn = () => alert().find((n) => hasClass(n, "cp-btn--primary"));
    assert.equal(retryBtn().findByType("span").children.join(""), "重新加载");

    // Blank Error message omits .cp-error-boundary-message
    mode = "blank";
    act(() => retryBtn().props.onClick());
    assert.equal(
      alert().findAll((n) => hasClass(n, "cp-error-boundary-message")).length,
      0,
    );

    // String throw surfaces normalized string
    mode = "string";
    act(() => retryBtn().props.onClick());
    assert.equal(
      alert().find((n) => hasClass(n, "cp-error-boundary-message")).children.join(""),
      "boom",
    );

    // Falsy null throw still triggers fallback UI with "未知错误"
    mode = "null";
    act(() => retryBtn().props.onClick());
    assert.equal(
      alert().find((n) => hasClass(n, "cp-error-boundary-message")).children.join(""),
      "未知错误",
    );

    // Clean recovery
    mode = "ok";
    act(() => retryBtn().props.onClick());
    assert.equal(resetCount, 4);
    assert.equal(view.root.findByProps({ "data-testid": "recovered" }).children.join(""), "已恢复");
  } finally {
    console.error = origConsoleError;
    act(() => view.unmount());
  }
});

test("kit.css is strictly scoped to .interview-app, defines valid --cp-* tokens, avoids dead/broken CSS rules, and covers all core classes", async () => {
  const [rawKitCss, rawTokensCss] = await Promise.all([
    readFile(KIT_CSS_PATH, "utf8"),
    readFile(TOKENS_CSS_PATH, "utf8"),
  ]);
  const css = stripCssComments(rawKitCss);
  const tokensCss = stripCssComments(rawTokensCss);

  assert.equal(/https?:\/\//i.test(css), false, "kit.css must not contain external URLs");
  assert.equal(/@import\b/i.test(css), false, "kit.css must not contain @import");
  assert.equal(/(^|[\s,}])(:root|html|body)\b/m.test(css), false, "kit.css must not leak global selectors");

  // Every non-@ rule selector in kit.css must start with .interview-app
  const strippedAtBlocks = css
    .replace(/@keyframes\s+[^{]+\{(?:[^{}]*|\{[^{}]*\})*\}/g, "")
    .replace(/@media\s*\([^)]+\)\s*\{([\s\S]*?\})\s*\}/g, "$1");
  const ruleHeaders = [...strippedAtBlocks.matchAll(/(?:^|\})\s*([^{}]+)\{/g)].map((m) => m[1].trim());
  assert.ok(ruleHeaders.length > 20, "Expected parsed CSS rule headers in kit.css");
  for (const header of ruleHeaders) {
    const selectors = header.split(",").map((s) => s.trim()).filter(Boolean);
    for (const sel of selectors) {
      assert.ok(
        sel.startsWith(".interview-app"),
        `Selector "${sel}" in kit.css must be scoped under .interview-app`,
      );
    }
  }

  // Every var(--cp-*) used in kit.css (except component-local --cp-segmented-pad) must be defined in tokens-v4.css
  const lightTokens = parseCustomProperties(extractCssBlock(tokensCss, ".interview-app"));
  const usedVars = new Set([...css.matchAll(/var\((--cp-[a-zA-Z0-9-]+)/g)].map((m) => m[1]));
  assert.ok(usedVars.size > 15, "Expected kit.css to consume --cp-* tokens");
  for (const token of usedVars) {
    if (token === "--cp-segmented-pad") continue;
    assert.ok(lightTokens.has(token), `Token ${token} referenced in kit.css is missing from tokens-v4.css`);
  }

  // Review catches: unknown gauge contrast, no invalid SVG transitions
  assert.match(css, /\.interview-app\s+\.cp-gauge-arc--UNKNOWN\s*\{[\s\S]*opacity:\s*0\.7\s*;/);
  assert.equal(/transition\s*:[^;]*\b(d|r)\b/.test(css), false);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.match(
    css,
    /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*\.interview-app\s+\.cp-waveform\.is-playing\s+\.cp-waveform-bar/,
    "reduced-motion rule must match .cp-waveform.is-playing .cp-waveform-bar specificity",
  );

  for (const cls of [
    ".cp-btn",
    ".cp-hw-toggle",
    ".cp-segmented",
    ".cp-chrono",
    ".cp-evidence-gauge",
    ".cp-radar-svg",
    ".cp-ai-orb",
    ".cp-waveform",
    ".cp-workspace-suspense",
    ".cp-dialog-panel",
    ".cp-error-boundary",
  ]) {
    assert.ok(css.includes(cls), `kit.css missing style rule for ${cls}`);
  }
});

test("InterviewWorkspace imports CSS in optical override order and wraps routes in ErrorBoundary with SkeletonCard fallback", async () => {
  const source = await readFile(INTERVIEW_WORKSPACE_PATH, "utf8");

  const interviewCssIdx = source.indexOf('import "./interview.css";');
  const tokensCssIdx = source.indexOf('import "./styles/tokens-v4.css";');
  const kitCssIdx = source.indexOf('import "./kit/kit.css";');

  assert.notEqual(interviewCssIdx, -1, 'Expected import "./interview.css";');
  assert.notEqual(tokensCssIdx, -1, 'Expected import "./styles/tokens-v4.css";');
  assert.notEqual(kitCssIdx, -1, 'Expected import "./kit/kit.css";');
  assert.ok(
    interviewCssIdx < tokensCssIdx && tokensCssIdx < kitCssIdx,
    "Expected CSS import order: ./interview.css -> ./styles/tokens-v4.css -> ./kit/kit.css",
  );

  assert.match(
    source,
    /import\s*\{\s*ErrorBoundary\s*,\s*SkeletonCard\s*\}\s*from\s*"\.\/kit";/,
    "Expected ErrorBoundary and SkeletonCard imported from ./kit",
  );

  const ebOpenIdx = source.indexOf("<ErrorBoundary");
  const suspenseOpenIdx = source.indexOf("<Suspense");
  const routesOpenIdx = source.indexOf("<Routes>");
  const routesCloseIdx = source.indexOf("</Routes>");
  const suspenseCloseIdx = source.indexOf("</Suspense>");
  const ebCloseIdx = source.indexOf("</ErrorBoundary>");

  assert.ok(
    ebOpenIdx !== -1 &&
      ebOpenIdx < suspenseOpenIdx &&
      suspenseOpenIdx < routesOpenIdx &&
      routesOpenIdx < routesCloseIdx &&
      routesCloseIdx < suspenseCloseIdx &&
      suspenseCloseIdx < ebCloseIdx,
    "Expected <ErrorBoundary> to wrap <Suspense> and <Routes>",
  );

  assert.match(
    source,
    /<ErrorBoundary[\s\S]*?fallbackMessage=\{english \? "Unknown error" : "未知错误"\}/,
    "Expected ErrorBoundary fallbackMessage i18n prop",
  );
  assert.match(
    source,
    /<div\s+className="cp-workspace-suspense"\s+role="status"\s+aria-label=\{english \? "Loading workspace…" : "正在打开工作区…"\}\s*>\s*<SkeletonCard\s+lines=\{3\}\s*\/>\s*<\/div>/,
    "Expected SkeletonCard Suspense fallback inside .cp-workspace-suspense without inline styles",
  );
  assert.equal(/style=\{\{/.test(source), false, "InterviewWorkspace.tsx must not use inline style={{}}");
});

function parseHexRgb(hex) {
  const clean = hex.replace("#", "");
  assert.equal(clean.length, 6, `Expected 6-digit hex color, got "${hex}"`);
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function resolveColorOver(colorStr, backdropHex) {
  const hexMatch = colorStr.trim().match(/^#([0-9a-f]{6})$/i);
  if (hexMatch) return parseHexRgb(colorStr.trim());
  const rgbaMatch = colorStr
    .trim()
    .match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i);
  assert.ok(rgbaMatch, `Unsupported color format "${colorStr}"`);
  const fg = [Number(rgbaMatch[1]), Number(rgbaMatch[2]), Number(rgbaMatch[3])];
  const alpha = rgbaMatch[4] !== undefined ? Number(rgbaMatch[4]) : 1;
  const bg = parseHexRgb(backdropHex);
  return fg.map((channel, i) => channel * alpha + bg[i] * (1 - alpha));
}

function relativeLuminance([r8, g8, b8]) {
  const [r, g, b] = [r8, g8, b8].map((v) => {
    const s = v / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(fgStr, bgStr, backdropHex = "#000000") {
  const l1 = relativeLuminance(resolveColorOver(fgStr, backdropHex));
  const l2 = relativeLuminance(resolveColorOver(bgStr, backdropHex));
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

test("tokens-v4.css meets WCAG AA contrast for Light & Dark text, >= 5.5:1 primary button gradients/solids, and status badges", async () => {
  const rawCss = await readFile(TOKENS_CSS_PATH, "utf8");
  const css = stripCssComments(rawCss);
  const lightProps = parseCustomProperties(extractCssBlock(css, ".interview-app"));
  const darkProps = parseCustomProperties(extractCssBlock(css, '.interview-app[data-interview-theme="dark"]'));

  for (const [label, props] of [
    ["Ceramic Light", lightProps],
    ["Smoked Obsidian Dark", darkProps],
  ]) {
    const canvas = props.get("--cp-bg-canvas");
    const elevated = props.get("--cp-bg-elevated");
    const onAccent = props.get("--cp-text-on-accent");

    for (const textToken of ["--cp-text-primary", "--cp-text-secondary", "--cp-text-muted"]) {
      const fg = props.get(textToken);
      assert.ok(
        contrastRatio(fg, canvas) >= 4.5,
        `${label} ${textToken} (${fg}) on canvas (${canvas}) must be >= 4.5:1`,
      );
      assert.ok(
        contrastRatio(fg, elevated) >= 4.5,
        `${label} ${textToken} (${fg}) on elevated (${elevated}) must be >= 4.5:1`,
      );
    }

    const accentSolid = props.get("--cp-accent-solid");
    assert.ok(
      contrastRatio(onAccent, accentSolid) >= 5.5,
      `${label} ${onAccent} on --cp-accent-solid (${accentSolid}) must be >= 5.5:1`,
    );

    const gradientStops = [...(props.get("--cp-accent-gradient") ?? "").matchAll(/#[0-9a-f]{6}/gi)].map(
      (m) => m[0],
    );
    assert.ok(gradientStops.length >= 2, `${label} --cp-accent-gradient must declare >= 2 hex stops`);
    for (const stop of gradientStops) {
      assert.ok(
        contrastRatio(onAccent, stop) >= 5.5,
        `${label} ${onAccent} on gradient stop (${stop}) must be >= 5.5:1`,
      );
    }

    for (const status of ["pass", "partial", "gap", "unknown"]) {
      const fg = props.get(`--cp-status-${status}-fg`);
      const bg = props.get(`--cp-status-${status}-bg`);
      assert.ok(
        contrastRatio(fg, bg, elevated) >= 4.5,
        `${label} --cp-status-${status}-fg (${fg}) on badge bg (${bg} over ${elevated}) must be >= 4.5:1`,
      );
      assert.ok(
        contrastRatio(fg, elevated) >= 4.5,
        `${label} --cp-status-${status}-fg (${fg}) on elevated (${elevated}) must be >= 4.5:1`,
      );
    }
  }
});

test("kit.css defends button hovers and active detent pills against .ia-chat specificity and centers ErrorBoundary", async () => {
  const rawKitCss = await readFile(KIT_CSS_PATH, "utf8");
  const css = stripCssComments(rawKitCss);

  for (const pattern of [
    /\.interview-app\s+button\.cp-btn--primary:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*var\(--cp-accent-gradient\);/,
    /\.interview-app\s+button\.cp-btn--danger:not\(:disabled\):hover\s*\{[\s\S]*?background:/,
    /\.interview-app\s+button\.cp-btn--secondary:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*var\(--cp-bg-elevated\);/,
    /\.interview-app\s+button\.cp-btn--ghost:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*var\(--cp-bg-hover\);/,
    /\.interview-app\s+button\.cp-hw-toggle:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*transparent;/,
    /\.interview-app\s+button\.cp-segmented-option:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*transparent;/,
    /\.interview-app\s+button\.cp-dialog-close\s*\{[\s\S]*?padding:\s*0;/,
    /\.interview-app\s+button\.cp-dialog-close:not\(:disabled\):hover\s*\{[\s\S]*?background:\s*var\(--cp-bg-hover\);/,
    /\.interview-app\s+\.cp-error-boundary\s*\{[\s\S]*?min-height:\s*48vh;[\s\S]*?display:\s*grid;[\s\S]*?place-items:\s*center;/,
  ]) {
    assert.match(css, pattern, `Expected kit.css rule matching ${pattern}`);
  }
});

test("HonestRadar, EvidenceGauge, AIThinkingOrb, and ErrorBoundary emit zero hardcoded Chinese when English i18n props are provided", () => {
  const hasCjk = /[\u4e00-\u9fff]/;

  const radarView = renderElement(
    h(HonestRadar, {
      ariaLabel: "Competency evidence radar",
      emptyLabel: "Need at least 3 domains",
      unknownLabel: "Unmeasured",
      targetLabel: "Target",
      domains: [
        { key: "sys", name: "System Design", current: 3, target: 4 },
        { key: "rag", name: "RAG Retrieval", current: null, target: 4, status: "UNKNOWN" },
        { key: "eval", name: "Evaluation", current: 2, target: 3 },
      ],
    }),
  );
  const gaugeView = renderElement(
    h(EvidenceGauge, {
      subtitle: "Verified Domains",
      unknownLabel: "Unknown",
      domains: [
        { key: "sys", name: "System Design", current: 3, target: 4 },
        { key: "rag", name: "RAG Retrieval", current: null, target: 4, status: "UNKNOWN" },
      ],
    }),
  );
  const orbView = renderElement(
    h(AIThinkingOrb, { defaultAriaLabel: "Thinking" }),
  );

  function ThrowNull() {
    throw null;
  }
  const origConsoleError = console.error;
  console.error = () => {};
  const ebView = renderElement(
    h(
      ErrorBoundary,
      {
        title: "Something went wrong",
        resetLabel: "Reload view",
        fallbackMessage: "Unknown error",
      },
      h(ThrowNull),
    ),
  );

  try {
    for (const [name, view] of [
      ["HonestRadar", radarView],
      ["EvidenceGauge", gaugeView],
      ["AIThinkingOrb", orbView],
      ["ErrorBoundary", ebView],
    ]) {
      const serialized = JSON.stringify(view.toJSON());
      assert.equal(hasCjk.test(serialized), false, `${name} leaked CJK text in English mode: ${serialized}`);
    }
  } finally {
    console.error = origConsoleError;
    act(() => radarView.unmount());
    act(() => gaugeView.unmount());
    act(() => orbView.unmount());
    act(() => ebView.unmount());
  }
});

test("ConfirmDialog Tab/Shift+Tab focus trap cycles between first and last buttons and pulls outside focus back inside", () => {
  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const listeners = new Map();
  let focusLog = [];
  const makeBtn = (id) => ({
    id,
    focus() {
      focusLog.push(id);
      globalThis.document.activeElement = this;
    },
  });
  const closeBtn = makeBtn("close");
  const cancelBtn = makeBtn("cancel");
  const confirmBtn = makeBtn("confirm");
  const outsideBtn = makeBtn("outside");

  globalThis.window = {
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (listeners.get(type) === fn) listeners.delete(type);
    },
  };
  globalThis.document = { activeElement: outsideBtn };

  const view = renderElement(
    h(ConfirmDialog, {
      open: true,
      title: "Delete session",
      confirmLabel: "Delete",
      cancelLabel: "Cancel",
      onConfirm() {},
      onCancel() {},
    }),
    {
      createNodeMock(element) {
        if (element.type === "div" && element.props?.role === "dialog") {
          return {
            focus() {
              focusLog.push("panel");
            },
            contains(node) {
              return node === closeBtn || node === cancelBtn || node === confirmBtn;
            },
            querySelectorAll() {
              return [closeBtn, cancelBtn, confirmBtn];
            },
          };
        }
        return null;
      },
    },
  );

  try {
    const keydown = listeners.get("keydown");
    assert.equal(typeof keydown, "function");
    assert.deepEqual(focusLog, ["close"]);

    // Shift+Tab from first -> wraps to last
    let prevented = 0;
    act(() => keydown({ key: "Tab", shiftKey: true, preventDefault: () => { prevented += 1; } }));
    assert.equal(prevented, 1);
    assert.equal(globalThis.document.activeElement, confirmBtn);

    // Tab from last -> wraps to first
    act(() => keydown({ key: "Tab", shiftKey: false, preventDefault: () => { prevented += 1; } }));
    assert.equal(prevented, 2);
    assert.equal(globalThis.document.activeElement, closeBtn);

    // Focus escaped outside panel -> Tab pulls to first, Shift+Tab pulls to last
    globalThis.document.activeElement = outsideBtn;
    act(() => keydown({ key: "Tab", shiftKey: false, preventDefault: () => { prevented += 1; } }));
    assert.equal(prevented, 3);
    assert.equal(globalThis.document.activeElement, closeBtn);

    globalThis.document.activeElement = outsideBtn;
    act(() => keydown({ key: "Tab", shiftKey: true, preventDefault: () => { prevented += 1; } }));
    assert.equal(prevented, 4);
    assert.equal(globalThis.document.activeElement, confirmBtn);
  } finally {
    act(() => view.unmount());
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
  }
});

test("PrecisionStepper and VernierSlider support wheel, keyboard, pointer, and clamping with tactile feedback", () => {
  const stepperValues = [];
  const sliderValues = [];
  const stepperListeners = new Map();
  const sliderListeners = new Map();

  function Harness() {
    const [count, setCount] = useState(3);
    const [ratio, setRatio] = useState(40);
    return h(
      "div",
      null,
      h(PrecisionStepper, {
        label: "单选数量",
        value: count,
        min: 0,
        max: 10,
        step: 1,
        unit: "题",
        onChange: (v) => {
          stepperValues.push(v);
          setCount(v);
        },
      }),
      h(VernierSlider, {
        label: "Chunk Size",
        value: ratio,
        min: 0,
        max: 100,
        step: 10,
        unit: "%",
        onChange: (v) => {
          sliderValues.push(v);
          setRatio(v);
        },
      }),
    );
  }

  const view = renderElement(h(Harness), {
    createNodeMock(element) {
      if (element.type === "div" && hasClass(element, "cp-stepper-drum")) {
        return {
          addEventListener(type, fn) {
            stepperListeners.set(type, fn);
          },
          removeEventListener() {},
        };
      }
      if (element.type === "div" && hasClass(element, "cp-vernier-track")) {
        return {
          addEventListener(type, fn) {
            sliderListeners.set(type, fn);
          },
          removeEventListener() {},
        };
      }
      return null;
    },
  });

  try {
    const spin = () => view.root.findByProps({ role: "spinbutton" });
    const vernier = () => view.root.findByProps({ role: "slider" });

    assert.equal(spin().props["aria-valuenow"], 3);
    act(() => stepperListeners.get("wheel")({ deltaY: -30, preventDefault() {} }));
    assert.equal(spin().props["aria-valuenow"], 4);
    act(() => spin().props.onKeyDown({ key: "End", preventDefault() {} }));
    assert.equal(spin().props["aria-valuenow"], 10);
    act(() => spin().props.onKeyDown({ key: "ArrowUp", preventDefault() {} }));
    assert.equal(spin().props["aria-valuenow"], 10);

    assert.equal(vernier().props["aria-valuenow"], 40);
    act(() => sliderListeners.get("wheel")({ deltaY: -20, preventDefault() {} }));
    assert.equal(vernier().props["aria-valuenow"], 50);
    act(() =>
      vernier().props.onPointerDown({
        pointerId: 1,
        button: 0,
        clientX: 80,
        currentTarget: { getBoundingClientRect: () => ({ left: 0, width: 100 }) },
      }),
    );
    assert.equal(vernier().props["aria-valuenow"], 80);
    assert.deepEqual(stepperValues, [4, 10]);
    assert.deepEqual(sliderValues, [50, 80]);
  } finally {
    act(() => view.unmount());
  }
});

test("LiveWaveform interactive scrubbing, EvidenceGauge domain selection, and tactile sound preference work safely", () => {
  // Tactile preference defaults on and toggles in memory even without DOM localStorage
  assert.equal(getTactileSoundEnabled(), true);
  setTactileSoundEnabled(false);
  assert.equal(getTactileSoundEnabled(), false);
  triggerTactile("tick");
  setTactileSoundEnabled(true);
  assert.equal(getTactileSoundEnabled(), true);

  const seeks = [];
  const selectedDomains = [];
  const domains = [
    { key: "rag", name: "RAG", current: 4, target: 4, status: "PASS" },
    { key: "agent", name: "Agent", current: null, target: 4, status: "UNKNOWN" },
  ];

  const view = renderElement(
    h(
      "div",
      null,
      h(LiveWaveform, {
        playing: true,
        bars: 12,
        progress: 0.5,
        onSeek: (r) => seeks.push(r),
      }),
      h(EvidenceGauge, {
        domains,
        selectedKey: "rag",
        onSelectDomain: (d) => selectedDomains.push(d.key),
      }),
      h(EvidenceGauge, {
        domains: [domains[0]],
        selectedKey: null,
        onSelectDomain: (d) => selectedDomains.push(`single:${d.key}`),
      }),
      h(VernierSlider, {
        label: "Disabled Slider",
        value: 50,
        min: 0,
        max: 100,
        disabled: true,
        onChange() {},
      }),
    ),
  );

  try {
    const wave = view.root.findByProps({ "data-playing": "true" });
    assert.equal(wave.props["aria-valuenow"], 50);
    assert.ok(hasClass(wave, "has-progress"));
    act(() => wave.props.onKeyDown({ key: "ArrowRight", preventDefault() {} }));
    assert.equal(seeks[0], 0.52);

    const agentArc = view.root.findByProps({ "data-domain-key": "agent" });
    act(() => agentArc.props.onClick());

    // Single-domain interactive EvidenceGauge has button role, tabIndex, and Enter key support
    const singleCircle = view.root.find((n) => n.type === "circle" && n.props["data-domain-key"] === "rag");
    assert.equal(singleCircle.props.role, "button");
    assert.equal(singleCircle.props.tabIndex, 0);
    act(() => singleCircle.props.onKeyDown({ key: "Enter", preventDefault() {} }));
    assert.deepEqual(selectedDomains, ["agent", "single:rag"]);

    // Disabled VernierSlider exposes aria-disabled and aria-labelledby
    const disabledSlider = view.root.find((n) => hasClass(n, "cp-vernier-track"));
    assert.equal(disabledSlider.props["aria-disabled"], true);
    assert.ok(typeof disabledSlider.props["aria-labelledby"] === "string");
  } finally {
    act(() => view.unmount());
  }
});

test("v4.7 polish foundation: semantic contrast/elevation tokens, rem type scale, unified auth icons, and color-blind EvidenceGauge legend & dash patterns", async () => {
  const rawTokens = stripCssComments(await readFile(TOKENS_CSS_PATH, "utf8"));
  const lightProps = parseCustomProperties(extractCssBlock(rawTokens, ".interview-app"));
  const darkProps = parseCustomProperties(extractCssBlock(rawTokens, '.interview-app[data-interview-theme="dark"]'));

  assert.equal((darkProps.get("--cp-text-muted") ?? "").toLowerCase(), "#9e978b");
  for (const token of [
    "--cp-text-placeholder",
    "--cp-border-control",
    "--cp-border-control-hover",
    "--cp-surface-card",
    "--cp-surface-recessed",
    "--cp-surface-active",
    "--cp-border-active",
    "--cp-focus-ring",
    "--cp-rim-elevated",
  ]) {
    assert.ok(lightProps.has(token), `Light theme missing ${token}`);
    assert.ok(darkProps.has(token), `Dark theme missing ${token}`);
  }
  for (const fontToken of [
    "--cp-font-size-xs",
    "--cp-font-size-sm",
    "--cp-font-size-base",
    "--cp-font-size-md",
    "--cp-font-size-lg",
    "--cp-font-size-hero",
  ]) {
    assert.match(lightProps.get(fontToken) ?? "", /rem/, `${fontToken} must use rem units`);
  }

  // Unified lucide icons for Auth UI
  const iconsView = renderElement(
    h(
      "div",
      null,
      h(Icon, { name: "eye", size: 16 }),
      h(Icon, { name: "eye-off", size: 16 }),
      h(Icon, { name: "shield-check", size: 14 }),
      h(Icon, { name: "terminal", size: 14 }),
      h(Icon, { name: "globe", size: 14 }),
    ),
  );
  try {
    const svgs = iconsView.root.findAllByType("svg");
    assert.equal(svgs.length, 5);
    for (const svg of svgs) {
      assert.equal(svg.props.strokeWidth, 1.5);
    }
  } finally {
    act(() => iconsView.unmount());
  }

  // EvidenceGauge non-color dash patterns, mount draw animation & dark spotlight in kit.css
  const rawKitCss = stripCssComments(await readFile(KIT_CSS_PATH, "utf8"));
  assert.match(rawKitCss, /\.cp-gauge-arc--PARTIAL\s*\{[^}]*stroke-dasharray:/);
  assert.match(rawKitCss, /\.cp-gauge-arc--GAP\s*\{[^}]*stroke-dasharray:/);
  assert.match(rawKitCss, /\.cp-gauge-arc--UNKNOWN\s*\{[^}]*stroke-dasharray:/);
  assert.match(rawKitCss, /@keyframes\s+cp-gauge-draw-solid/);
  assert.match(rawKitCss, /\.cp-spotlight-card::before/);
  assert.match(rawTokens, /data-theme-transition="true"/);

  // EvidenceGauge optional color-blind legend emits zero Chinese when English labels are passed
  const gaugeWithLegend = renderElement(
    h(EvidenceGauge, {
      domains: [
        { key: "rag", name: "RAG", current: 4.1, target: 4.0, status: "PASS" },
        { key: "ctx", name: "Context", current: 3.1, target: 4.0, status: "PARTIAL" },
        { key: "sys", name: "Systems", current: 2.0, target: 4.0, status: "GAP" },
        { key: "eval", name: "Eval", current: null, target: 4.0, status: "UNKNOWN" },
      ],
      subtitle: "evidenced",
      unknownLabel: "UNKNOWN",
      showLegend: true,
      legendLabels: { pass: "Pass", partial: "Partial", gap: "Gap", unknown: "Unknown" },
    }),
  );
  try {
    const legend = gaugeWithLegend.root.findByProps({ className: "cp-gauge-legend" });
    const serialized = JSON.stringify(gaugeWithLegend.toJSON());
    assert.ok(legend, "Expected cp-gauge-legend when showLegend is true");
    assert.match(serialized, /Pass/);
    assert.match(serialized, /Partial/);
    assert.match(serialized, /Gap/);
    assert.match(serialized, /Unknown/);
    assert.equal(/[\u4e00-\u9fff]/.test(serialized), false, "English legend must emit zero Chinese");
  } finally {
    act(() => gaugeWithLegend.unmount());
  }
});
