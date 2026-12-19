import DOMPurify from "dompurify";

const REVIEW_ALLOWED_TAGS = [
  "a",
  "b",
  "blockquote",
  "br",
  "caption",
  "code",
  "dd",
  "del",
  "details",
  "div",
  "dl",
  "dt",
  "em",
  "figcaption",
  "figure",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "hr",
  "i",
  "kbd",
  "li",
  "mark",
  "ol",
  "p",
  "pre",
  "s",
  "samp",
  "small",
  "span",
  "strong",
  "sub",
  "summary",
  "sup",
  "table",
  "tbody",
  "td",
  "tfoot",
  "th",
  "thead",
  "tr",
  "u",
  "ul",
  "var",
];

const REVIEW_FORBID_TAGS = [
  "audio",
  "embed",
  "iframe",
  "img",
  "input",
  "link",
  "math",
  "noscript",
  "object",
  "script",
  "select",
  "style",
  "svg",
  "template",
  "textarea",
  "video",
];

const REVIEW_FORBID_CONTENTS = [
  "embed",
  "input",
  "link",
  "object",
  "select",
  "textarea",
];

const REVIEW_ALLOWED_ATTR = [
  "class",
  "href",
  "target",
  "rel",
  "colspan",
  "rowspan",
  "start",
  "open",
];

const ANSWER_CLASSES = new Set(
  "answer-flow ans-context-missing ans-elevator ans-elevator-label ans-foot ans-rubric ans-script ans-script-label ans-terms ans-tldr ans-tldr-label an b-ana b-det b-fast b-fol b-term badge block company fu-a fu-a-missing fu-item fu-list fu-q note qa qa-h qa-no qa-t qu tag term-item terms-grid".split(
    " ",
  ),
);

const HTTP_URI_RE = /^https?:\/\//i;
const SMALL_INT_RE = /^\d{1,3}$/;

type PurifierInstance = ReturnType<typeof DOMPurify>;

const reviewPurifiers = new WeakMap<object, PurifierInstance>();
const mermaidPurifiers = new WeakMap<object, PurifierInstance>();

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function enforceReviewAttributes(node: Element): void {
  const tag = (node.localName || node.tagName || "").toLowerCase();

  if (node.hasAttribute("class")) {
    const rawClass = node.getAttribute("class") ?? "";
    const filtered = rawClass.split(/\s+/).filter((part) => ANSWER_CLASSES.has(part));
    if (filtered.length > 0) {
      node.setAttribute("class", filtered.join(" "));
    } else {
      node.removeAttribute("class");
    }
  }

  if (tag === "a") {
    const href = node.getAttribute("href");
    if (href && HTTP_URI_RE.test(href.trim())) {
      node.setAttribute("href", href.trim());
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer");
    } else {
      node.removeAttribute("href");
      node.removeAttribute("target");
      node.removeAttribute("rel");
    }
  } else {
    node.removeAttribute("href");
    node.removeAttribute("target");
    node.removeAttribute("rel");
  }

  for (const attr of ["colspan", "rowspan"] as const) {
    if (node.hasAttribute(attr)) {
      const value = node.getAttribute(attr) ?? "";
      if ((tag !== "td" && tag !== "th") || !SMALL_INT_RE.test(value)) {
        node.removeAttribute(attr);
      }
    }
  }

  if (node.hasAttribute("start")) {
    const value = node.getAttribute("start") ?? "";
    if (tag !== "ol" || !SMALL_INT_RE.test(value)) {
      node.removeAttribute("start");
    }
  }

  if (tag === "details") {
    node.setAttribute("open", "");
  } else if (node.hasAttribute("open")) {
    node.removeAttribute("open");
  }
}

function createIsolatedPurifier(): PurifierInstance | null {
  if (typeof window === "undefined") {
    return null;
  }
  const instance = DOMPurify(window);
  if (!instance.isSupported) {
    return null;
  }
  return instance;
}

function getReviewPurifier(): PurifierInstance | null {
  if (typeof window === "undefined") {
    return null;
  }
  const cached = reviewPurifiers.get(window);
  if (cached) {
    return cached.isSupported ? cached : null;
  }
  const instance = createIsolatedPurifier();
  if (!instance) {
    return null;
  }
  instance.addHook("afterSanitizeAttributes", enforceReviewAttributes);
  reviewPurifiers.set(window, instance);
  return instance;
}

function getMermaidPurifier(): PurifierInstance | null {
  if (typeof window === "undefined") {
    return null;
  }
  const cached = mermaidPurifiers.get(window);
  if (cached) {
    return cached.isSupported ? cached : null;
  }
  const instance = createIsolatedPurifier();
  if (!instance) {
    return null;
  }
  mermaidPurifiers.set(window, instance);
  return instance;
}

export function sanitizeReviewAnswer(html: string): string {
  if (!html) return "";
  const purifier = getReviewPurifier();
  if (!purifier) {
    return escapeHtml(html);
  }
  return purifier.sanitize(html, {
    ALLOWED_TAGS: [...REVIEW_ALLOWED_TAGS],
    FORBID_TAGS: [...REVIEW_FORBID_TAGS],
    ADD_FORBID_CONTENTS: [...REVIEW_FORBID_CONTENTS],
    ALLOWED_ATTR: [...REVIEW_ALLOWED_ATTR],
    ADD_URI_SAFE_ATTR: ["colspan", "rowspan", "start", "target", "rel", "open"],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    ALLOWED_URI_REGEXP: HTTP_URI_RE,
  });
}

export function sanitizeMermaidSvg(svg: string): string {
  if (!svg) return "";
  const purifier = getMermaidPurifier();
  if (!purifier) {
    return escapeHtml(svg);
  }
  return purifier.sanitize(svg, {
    USE_PROFILES: { svg: true, svgFilters: true, html: true },
    ADD_TAGS: ["foreignObject"],
    HTML_INTEGRATION_POINTS: { foreignobject: true },
    FORBID_TAGS: ["script", "iframe", "object", "embed", "form", "input"],
    FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover", "onfocus", "onblur"],
    ALLOW_DATA_ATTR: false,
  });
}
