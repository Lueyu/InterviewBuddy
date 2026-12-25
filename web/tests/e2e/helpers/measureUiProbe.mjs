import assert from "node:assert/strict";

/**
 * Self-contained Playwright geometry, 5-point elementFromPoint hit-testing,
 * horizontal overflow, heading, composer/thread density, and media integrity probe.
 *
 * Adapted from polish-responsive-ui's measure-ui.cjs with zero external host-path
 * dependencies so `npm run test:e2e:fullstack` works portably in CI and local checkouts.
 */
export async function measureUiInPage(
  page,
  {
    targets = {},
    rows = null,
    edge = 2,
    composerSelector = null,
    threadSelector = null,
  } = {},
) {
  return page.evaluate(
    ({ targets: targetMap, rows: rowsSelector, edge: edgeInset, composerSelector: compSel, threadSelector: thrSel }) => {
      const doc = document.documentElement;
      const vv = window.visualViewport;
      const left = vv?.offsetLeft ?? 0;
      const top = vv?.offsetTop ?? 0;
      const width = vv?.width ?? doc.clientWidth;
      const height = vv?.height ?? doc.clientHeight;
      const view = { left, top, right: left + width, bottom: top + height };
      const round = (n) => Math.round(n * 10) / 10;
      const inset = Number.isFinite(edgeInset) && edgeInset > 0 ? edgeInset : 2;
      const action =
        'button,a[href],input,select,textarea,summary,[role="button"],[role="link"],[role="tab"],[contenteditable="true"]';

      function sample(el, checkAction) {
        const r = el.getBoundingClientRect();
        const css = getComputedStyle(el);
        if (!r.width || !r.height || css.visibility !== "visible" || css.display === "none") {
          return { state: "hidden" };
        }
        const clip = { ...view };
        for (let a = el; a; a = a.parentElement) {
          const st = getComputedStyle(a);
          if (Number(st.opacity) === 0 || st.contentVisibility === "hidden" || st.display === "none") {
            return { state: "hidden" };
          }
          if (a === el || a === doc || a === document.body) continue;
          const b = a.getBoundingClientRect();
          if (st.overflowX !== "visible") {
            const x = b.left + a.clientLeft;
            clip.left = Math.max(clip.left, x);
            clip.right = Math.min(clip.right, x + a.clientWidth);
          }
          if (st.overflowY !== "visible") {
            const y = b.top + a.clientTop;
            clip.top = Math.max(clip.top, y);
            clip.bottom = Math.min(clip.bottom, y + a.clientHeight);
          }
        }
        const w = Math.max(0, Math.min(clip.right, r.right) - Math.max(clip.left, r.left));
        const h = Math.max(0, Math.min(clip.bottom, r.bottom) - Math.max(clip.top, r.top));
        const state =
          !w || !h
            ? "outside"
            : w + 0.5 >= r.width && h + 0.5 >= r.height
              ? "inside"
              : "partial";
        const x = r.left + r.width / 2;
        const y = r.top + r.height / 2;
        const dx = Math.min(inset, r.width / 2);
        const dy = Math.min(inset, r.height / 2);
        const points = {
          center: [x, y],
          top: [x, r.top + dy],
          bottom: [x, r.bottom - dy],
          left: [r.left + dx, y],
          right: [r.right - dx, y],
        };
        const hits = {};
        const hitDetails = {};
        for (const [key, [px, py]] of Object.entries(points)) {
          if (px < view.left || px >= view.right || py < view.top || py >= view.bottom) {
            hits[key] = "outside";
            continue;
          }
          const node = document.elementFromPoint(px, py);
          const nested = checkAction && node?.closest(action);
          hits[key] = !node
            ? "none"
            : !el.contains(node)
              ? "other"
              : nested && nested !== el && el.contains(nested)
                ? "nested"
                : "own";
          if (hits[key] === "other" && node) {
            hitDetails[key] = `${node.tagName.toLowerCase()}${node.id ? `#${node.id}` : ""}${
              typeof node.className === "string" && node.className.trim()
                ? `.${node.className.trim().split(/\s+/).slice(0, 2).join(".")}`
                : ""
            }`;
          }
        }
        const gridCols =
          css.display.includes("grid") && css.gridTemplateColumns !== "none"
            ? css.gridTemplateColumns.trim().split(/\s+/).length
            : null;
        const borders = [
          css.borderTopWidth,
          css.borderRightWidth,
          css.borderBottomWidth,
          css.borderLeftWidth,
        ].map((v) => round(parseFloat(v) || 0));
        const style = { display: css.display, borders };
        if (gridCols) style.gridCols = gridCols;
        if (css.display.includes("flex")) style.flexDir = css.flexDirection;
        if (borders.some((n) => n > 0)) {
          style.borderColors = [
            css.borderTopColor,
            css.borderRightColor,
            css.borderBottomColor,
            css.borderLeftColor,
          ];
        }
        if (css.boxShadow && css.boxShadow !== "none") style.boxShadow = css.boxShadow;
        return {
          state,
          box: {
            x: round(r.left),
            y: round(r.top),
            w: round(r.width),
            h: round(r.height),
            bottom: round(r.bottom),
          },
          visibleBox: { w: round(w), h: round(h) },
          font: css.fontSize,
          line: css.lineHeight,
          style,
          disabled: el.matches(":disabled") || !!el.closest('[inert],[aria-disabled="true"]'),
          fragments: el.getClientRects().length,
          hits,
          ...(Object.keys(hitDetails).length ? { hitDetails } : {}),
        };
      }

      function pickVisible(selector) {
        const nodes = Array.from(document.querySelectorAll(selector));
        if (nodes.length === 0) return { state: "missing", count: 0 };
        if (nodes.length === 1) return sample(nodes[0], true);
        const visible = nodes.filter((el) => {
          const r = el.getBoundingClientRect();
          const css = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && css.visibility === "visible" && css.display !== "none";
        });
        if (visible.length === 1) return sample(visible[0], true);
        if (visible.length === 0) return { state: "hidden", count: nodes.length };
        return sample(visible[0], true);
      }

      const h1Nodes = Array.from(document.querySelectorAll("h1")).filter((el) => {
        const r = el.getBoundingClientRect();
        const css = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && css.visibility === "visible" && css.display !== "none";
      });
      const h1Report = h1Nodes.length > 0 ? sample(h1Nodes[0], false) : { state: "missing", count: 0 };

      const report = {
        viewport: {
          width: round(width),
          height: round(height),
          dpr: devicePixelRatio,
          scale: vv?.scale ?? 1,
          layoutWidth: doc.clientWidth,
          overflowX: Math.max(0, doc.scrollWidth - doc.clientWidth),
        },
        h1: h1Report,
        targets: Object.fromEntries(
          Object.entries(targetMap).map(([key, selector]) => [key, pickVisible(selector)]),
        ),
      };

      if (rowsSelector) {
        const counts = { matched: 0, hidden: 0, outside: 0, partial: 0, inside: 0, insideFiveHits: 0 };
        let firstTop = Infinity;
        for (const row of document.querySelectorAll(rowsSelector)) {
          const data = sample(row, false);
          counts.matched += 1;
          counts[data.state] = (counts[data.state] || 0) + 1;
          if (data.box && data.box.y < firstTop) firstTop = data.box.y;
          if (data.state === "inside" && Object.values(data.hits || {}).every((v) => v === "own")) {
            counts.insideFiveHits += 1;
          }
        }
        if (Number.isFinite(firstTop)) {
          counts.firstTop = firstTop;
          counts.aboveFoldPct = round(
            (Math.max(0, Math.min(height, view.bottom - firstTop)) / (height || 1)) * 100,
          );
        }
        report.rows = counts;
      }

      if (compSel) {
        const compEl = document.querySelector(compSel);
        const thrEl = thrSel ? document.querySelector(thrSel) : null;
        if (compEl) {
          const cr = compEl.getBoundingClientRect();
          const tr = thrEl ? thrEl.getBoundingClientRect() : null;
          const thrLineHeight = thrEl ? parseFloat(getComputedStyle(thrEl).lineHeight) || 22 : 22;
          const visibleThreadHeight = tr
            ? Math.max(0, Math.min(cr.top, tr.bottom, view.bottom) - Math.max(tr.top, view.top))
            : null;
          report.composerMetrics = {
            heightPx: round(cr.height),
            viewportHeightPx: round(height),
            heightRatio: height > 0 ? Math.round((cr.height / height) * 1000) / 1000 : 0,
            visibleThreadHeightPx: visibleThreadHeight != null ? round(visibleThreadHeight) : null,
            estimatedThreadLines:
              visibleThreadHeight != null && thrLineHeight > 0
                ? Math.round((visibleThreadHeight / thrLineHeight) * 10) / 10
                : null,
          };
        }
      }

      const brokenImgs = [];
      for (const img of document.querySelectorAll("img")) {
        const style = getComputedStyle(img);
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") continue;
        const rect = img.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) continue;
        if (!img.complete || img.naturalWidth === 0) {
          brokenImgs.push({ src: img.getAttribute("src"), alt: img.getAttribute("alt") });
        }
      }
      const brokenSvgs = [];
      for (const svg of document.querySelectorAll("svg")) {
        const hasGraphics = Array.from(svg.children).some(
          (el) => !["defs", "title", "desc", "metadata", "style", "symbol"].includes(el.tagName.toLowerCase()),
        );
        if (!hasGraphics) continue;
        const isVisible =
          typeof svg.checkVisibility === "function"
            ? svg.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
            : true;
        if (!isVisible) continue;
        const parentRect = svg.parentElement?.getBoundingClientRect();
        if (parentRect && parentRect.width === 0 && parentRect.height === 0) continue;
        const rect = svg.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) {
          brokenSvgs.push({ className: svg.getAttribute("class") || "", viewBox: svg.getAttribute("viewBox") || "" });
        }
      }
      report.media = { brokenImgs, brokenSvgs };

      return report;
    },
    { targets, rows, edge, composerSelector, threadSelector },
  );
}

/**
 * Enforce zero horizontal overflow, unoccluded in-viewport primary targets,
 * and zero broken images/SVGs on a measureUiInPage report.
 */
export function assertMeasureUiClean(report, label, options = {}) {
  const {
    requirePresent = [],
    requireFivePointOwn = [],
    allowOccludedTargets = [],
    maxComposerRatio = null,
    minThreadLines = null,
  } = options;

  assert.equal(
    report.viewport.overflowX,
    0,
    `[${label}] Horizontal overflow detected: overflowX=${report.viewport.overflowX}px (viewport=${report.viewport.width}x${report.viewport.height})`,
  );
  assert.deepEqual(
    report.media.brokenImgs,
    [],
    `[${label}] Broken <img> elements found: ${JSON.stringify(report.media.brokenImgs)}`,
  );
  assert.deepEqual(
    report.media.brokenSvgs,
    [],
    `[${label}] Collapsed visible <svg> elements found: ${JSON.stringify(report.media.brokenSvgs)}`,
  );

  const targets = report.targets || {};

  for (const key of requirePresent) {
    const data = targets[key];
    assert.ok(
      data && data.state !== "missing" && data.state !== "hidden",
      `[${label}] Required target "${key}" is not visibly present: ${JSON.stringify(data || null)}`,
    );
  }

  for (const key of requireFivePointOwn) {
    const data = targets[key];
    assert.ok(
      data && data.state === "inside",
      `[${label}] Required 5-point target "${key}" must be fully inside viewport, got: ${JSON.stringify(data || null)}`,
    );
    const hits = data.hits || {};
    for (const pt of ["center", "top", "bottom", "left", "right"]) {
      const val = hits[pt];
      assert.ok(
        val === "own" || val === "nested",
        `[${label}] Target "${key}" failed 5-point hit-test at ${pt}: ${JSON.stringify(hits)} (details=${JSON.stringify(data.hitDetails || {})}, box=${JSON.stringify(data.box)})`,
      );
    }
  }

  for (const [key, data] of Object.entries(targets)) {
    if (allowOccludedTargets.includes(key)) continue;
    if (!data || data.state === "missing" || data.state === "hidden" || data.state === "outside") {
      continue;
    }
    const hits = data.hits || {};
    if (hits.center && hits.center !== "outside") {
      assert.ok(
        hits.center === "own" || hits.center === "nested",
        `[${label}] Primary target "${key}" center is occluded (hits=${JSON.stringify(hits)}, details=${JSON.stringify(data.hitDetails || {})}, box=${JSON.stringify(data.box)})`,
      );
    }
  }

  if (maxComposerRatio != null) {
    assert.ok(
      report.composerMetrics != null,
      `[${label}] maxComposerRatio=${maxComposerRatio} was requested but composerMetrics is missing (composer selector not matched)`,
    );
    assert.ok(
      report.composerMetrics.heightRatio <= maxComposerRatio,
      `[${label}] Composer height ratio ${report.composerMetrics.heightRatio} exceeded max ${maxComposerRatio} (${report.composerMetrics.heightPx}px / ${report.composerMetrics.viewportHeightPx}px)`,
    );
  }
  if (minThreadLines != null) {
    assert.ok(
      report.composerMetrics?.estimatedThreadLines != null,
      `[${label}] minThreadLines=${minThreadLines} was requested but estimatedThreadLines is missing (thread selector not matched)`,
    );
    assert.ok(
      report.composerMetrics.estimatedThreadLines >= minThreadLines,
      `[${label}] Visible thread lines ${report.composerMetrics.estimatedThreadLines} < minimum ${minThreadLines} (${report.composerMetrics.visibleThreadHeightPx}px)`,
    );
  }
}
