import { useEffect, useMemo, useRef, useState } from "react";
import { Compartment, EditorState, Transaction, type Extension } from "@codemirror/state";
import {
  EditorView,
  drawSelection,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  placeholder as cmPlaceholder,
} from "@codemirror/view";
import {
  HighlightStyle,
  bracketMatching,
  foldGutter,
  foldKeymap,
  indentOnInput,
  indentUnit,
  syntaxHighlighting,
} from "@codemirror/language";
import {
  defaultKeymap,
  history,
  historyKeymap,
  indentWithTab,
  toggleComment,
} from "@codemirror/commands";
import { closeBrackets, closeBracketsKeymap } from "@codemirror/autocomplete";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { go } from "@codemirror/lang-go";
import { java } from "@codemirror/lang-java";
import { sql } from "@codemirror/lang-sql";
import { json } from "@codemirror/lang-json";
import { tags } from "@lezer/highlight";
import { Maximize2, Minimize2, Play, RotateCcw } from "lucide-react";
import { useLocale } from "../../i18n";
import { runPythonInBrowserWasm, type PyodideRunResult } from "../../lib/pyodideRunner";
import { useIsMobile } from "../mobile/useMobileViewport";
import { useCopy } from "./examState";

export type SupportedCodeLang =
  "python" | "typescript" | "javascript" | "go" | "java" | "sql" | "json" | "plaintext";

const CODE_LANGUAGE_OPTIONS: readonly {
  id: SupportedCodeLang;
  label: string;
  comment: string;
}[] = [
  { id: "python", label: "Python", comment: "#" },
  { id: "typescript", label: "TypeScript", comment: "//" },
  { id: "javascript", label: "JavaScript", comment: "//" },
  { id: "go", label: "Go", comment: "//" },
  { id: "java", label: "Java", comment: "//" },
  { id: "sql", label: "SQL", comment: "--" },
  { id: "json", label: "JSON", comment: "//" },
  { id: "plaintext", label: "Plain Text", comment: "#" },
];

export function appendCodeNote(code: string, language: SupportedCodeLang, note: string): string {
  if (!note.trim()) return code;
  const prefix = CODE_LANGUAGE_OPTIONS.find((o) => o.id === language)?.comment ?? "#";
  const sep = code && !code.endsWith("\n") ? "\n" : "";
  // A multi-line transcript must never add executable lines.
  const lines = note.trim().split(/\r\n|[\r\n\u2028\u2029]/).map((line) => `${prefix} ${line}`);
  return `${code}${sep}${lines.join("\n")}\n`;
}

export function inferCodeLanguage(
  explicit?: string | null,
  snippet?: string | null,
  title?: string | null,
): SupportedCodeLang {
  const norm = (explicit ?? "").trim().toLowerCase();
  if (norm === "py" || norm === "python" || norm === "python3") return "python";
  if (norm === "ts" || norm === "tsx" || norm === "typescript") return "typescript";
  if (norm === "js" || norm === "jsx" || norm === "javascript") return "javascript";
  if (norm === "go" || norm === "golang") return "go";
  if (norm === "java") return "java";
  if (norm === "sql" || norm === "postgres" || norm === "postgresql" || norm === "mysql")
    return "sql";
  if (norm === "json") return "json";
  if (norm === "text" || norm === "plaintext") return "plaintext";

  const probe = `${title ?? ""}\n${snippet ?? ""}`.toLowerCase();
  if (/\b(typescript|interface\s+\w+|:\s*promise<|readonly\s+\w+)\b/.test(probe))
    return "typescript";
  if (/\b(func\s+\w+\(|package\s+\w+|goroutine|chan\s+|golang)\b/.test(probe)) return "go";
  if (/\b(public\s+class|synchronized|completablefuture|concurrenthashmap)\b/.test(probe))
    return "java";
  if (/\b(select\s+.+\s+from\s+|create\s+table|group\s+by|window\s+function)\b/.test(probe))
    return "sql";
  if (/\b(javascript|const\s+\w+\s*=\s*\(|async\s+function)\b/.test(probe)) return "javascript";
  return "python";
}

function languageExtension(lang: SupportedCodeLang): Extension {
  switch (lang) {
    case "python":
      return python();
    case "typescript":
      return javascript({ typescript: true, jsx: true });
    case "javascript":
      return javascript({ jsx: true });
    case "go":
      return go();
    case "java":
      return java();
    case "sql":
      return sql();
    case "json":
      return json();
    default:
      return [];
  }
}

const obsidianSyntax = HighlightStyle.define([
  { tag: tags.keyword, color: "#7ab0c7", fontWeight: "600" },
  { tag: [tags.name, tags.deleted, tags.character, tags.macroName], color: "#f2efe9" },
  { tag: [tags.function(tags.variableName), tags.labelName], color: "#9dc5d8" },
  { tag: [tags.color, tags.constant(tags.name), tags.standard(tags.name)], color: "#d9a45b" },
  { tag: [tags.definition(tags.name), tags.separator], color: "#faf8f3" },
  {
    tag: [tags.typeName, tags.className, tags.number, tags.changed, tags.annotation],
    color: "#5ec295",
  },
  {
    tag: [tags.operator, tags.operatorKeyword, tags.url, tags.escape, tags.regexp],
    color: "#8bb8cc",
  },
  { tag: [tags.meta, tags.comment], color: "#8f887c", fontStyle: "italic" },
  { tag: tags.string, color: "#e0b370" },
  { tag: tags.bool, color: "#e47c70" },
]);

const obsidianTheme = EditorView.theme(
  {
    "&": {
      backgroundColor: "#191815",
      color: "#f2efe9",
      fontSize: "13.5px",
      fontFamily: "var(--cp-font-mono, 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace)",
      height: "100%",
    },
    ".cm-scroller": {
      overflow: "auto",
      lineHeight: "1.62",
      fontFamily: "inherit",
    },
    ".cm-content": {
      caretColor: "#7ab0c7",
      padding: "12px 0",
      minHeight: "300px",
    },
    ".cm-gutters": {
      backgroundColor: "#141311",
      color: "#8f887c",
      borderRight: "1px solid rgba(242, 239, 233, 0.08)",
      paddingRight: "6px",
    },
    ".cm-activeLineGutter": {
      backgroundColor: "rgba(122, 176, 199, 0.14)",
      color: "#f2efe9",
    },
    ".cm-activeLine": {
      backgroundColor: "rgba(122, 176, 199, 0.08)",
    },
    "&.cm-focused .cm-cursor": {
      borderLeftColor: "#7ab0c7",
      borderLeftWidth: "2px",
    },
    "&.cm-focused .cm-selectionBackground, ::selection": {
      backgroundColor: "rgba(122, 176, 199, 0.28)",
    },
    ".cm-matchingBracket": {
      backgroundColor: "rgba(122, 176, 199, 0.28)",
      outline: "1px solid rgba(122, 176, 199, 0.55)",
    },
    ".cm-placeholder": {
      color: "#7a7368",
    },
  },
  { dark: true },
);

export interface CodeEditorProps {
  value: string;
  onChange: (next: string) => void;
  language: SupportedCodeLang;
  onLanguageChange: (lang: SupportedCodeLang) => void;
  starterCode?: string | null;
  codeSnippet?: string | null;
  disabled?: boolean;
  placeholder?: string;
  ariaLabel?: string;
  onTabUsed?: () => void;
  onTemplateReset?: () => void;
  onFullscreenToggle?: (fullscreen: boolean) => void;
  extraToolbarSlot?: React.ReactNode;
}

function canMountCodeMirror(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof document !== "undefined" &&
    typeof Range !== "undefined" &&
    typeof document.createRange === "function"
  );
}

export function CodeEditor({
  value,
  onChange,
  language,
  onLanguageChange,
  starterCode,
  codeSnippet,
  disabled = false,
  placeholder,
  ariaLabel,
  onTabUsed,
  onTemplateReset,
  onFullscreenToggle,
  extraToolbarSlot,
}: CodeEditorProps) {
  const copy = useCopy();
  const english = useLocale() === "en";
  const mqMobile = useIsMobile();
  const isStrictMobile =
    mqMobile ||
    (typeof window !== "undefined" &&
      typeof window.innerWidth === "number" &&
      window.innerWidth > 0 &&
      window.innerWidth <= 768);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const langCompartment = useRef(new Compartment());
  const readOnlyCompartment = useRef(new Compartment());
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  const onTabUsedRef = useRef(onTabUsed);
  onTabUsedRef.current = onTabUsed;
  const valueRef = useRef(value);
  valueRef.current = value;

  const [fullscreen, setFullscreen] = useState(false);
  const [cursorInfo, setCursorInfo] = useState({ line: 1, col: 1, lines: 1 });
  const [wasmRunning, setWasmRunning] = useState(false);
  const [wasmResult, setWasmResult] = useState<PyodideRunResult | null>(null);
  const wasmAbort = useRef<AbortController | null>(null);
  useEffect(() => () => wasmAbort.current?.abort(), []);
  useEffect(() => {
    wasmAbort.current?.abort();
    setWasmResult(null);
  }, [value, language]);
  const [mobileKeypoint, setMobileKeypoint] = useState("");
  const previewRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const preview = previewRef.current;
    if (preview && isStrictMobile && value !== starterCode) preview.scrollTop = preview.scrollHeight;
  }, [isStrictMobile, value, starterCode]);
  const supportsCm = useMemo(() => !isStrictMobile && canMountCodeMirror(), [isStrictMobile]);
  const languageRef = useRef(language);
  languageRef.current = language;
  const disabledRef = useRef(disabled);
  disabledRef.current = disabled;

  useEffect(() => {
    if (!fullscreen || typeof window === "undefined") return;
    const onEsc = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setFullscreen(false);
        onFullscreenToggle?.(false);
      }
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [fullscreen, onFullscreenToggle]);

  useEffect(() => {
    if (!supportsCm || !hostRef.current) return;
    const host = hostRef.current;

    const tabTracker = keymap.of([
      {
        key: "Tab",
        run: (v) => {
          onTabUsedRef.current?.();
          return indentWithTab.run ? indentWithTab.run(v) : false;
        },
        shift: indentWithTab.shift,
      },
      {
        key: "Mod-/",
        run: toggleComment,
      },
    ]);

    const state = EditorState.create({
      doc: valueRef.current,
      extensions: [
        lineNumbers(),
        highlightActiveLineGutter(),
        highlightActiveLine(),
        history(),
        foldGutter(),
        drawSelection(),
        indentOnInput(),
        indentUnit.of("    "),
        bracketMatching(),
        closeBrackets(),
        EditorView.lineWrapping,
        obsidianTheme,
        syntaxHighlighting(obsidianSyntax),
        langCompartment.current.of(languageExtension(languageRef.current)),
        readOnlyCompartment.current.of([
          EditorState.readOnly.of(disabledRef.current),
          EditorView.editable.of(!disabledRef.current),
        ]),
        placeholder ? cmPlaceholder(placeholder) : [],
        keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...historyKeymap, ...foldKeymap]),
        tabTracker,
        EditorView.updateListener.of((update) => {
          if (update.docChanged && !update.transactions.some((tx) => tx.annotation(Transaction.remote))) {
            const text = update.state.doc.toString();
            valueRef.current = text;
            onChangeRef.current(text);
          }
          if (update.selectionSet || update.docChanged) {
            const head = update.state.selection.main.head;
            const lineObj = update.state.doc.lineAt(head);
            setCursorInfo({
              line: lineObj.number,
              col: head - lineObj.from + 1,
              lines: update.state.doc.lines,
            });
          }
        }),
      ],
    });

    const view = new EditorView({ state, parent: host });
    viewRef.current = view;

    return () => {
      view.destroy();
      viewRef.current = null;
    };
  }, [supportsCm, placeholder]);

  // Keep external value changes (e.g. question switch, draft reconcile, reset, voice insert) synced
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (current !== value) {
      view.dispatch({
        changes: { from: 0, to: current.length, insert: value },
        annotations: [Transaction.remote.of(true), Transaction.addToHistory.of(false)],
      });
    }
  }, [value]);

  // Reconfigure language dynamically without remounting editor
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: langCompartment.current.reconfigure(languageExtension(language)),
    });
  }, [language]);

  // Reconfigure readOnly dynamically
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: readOnlyCompartment.current.reconfigure([
        EditorState.readOnly.of(disabled),
        EditorView.editable.of(!disabled),
      ]),
    });
  }, [disabled]);

  function handleResetStarter() {
    const template = starterCode || codeSnippet || "";
    if (!template) return;
    onChange(template);
    onTemplateReset?.();
  }

  function handleToggleFullscreen() {
    setFullscreen((cur) => {
      const next = !cur;
      onFullscreenToggle?.(next);
      return next;
    });
  }

  function handleInsertSymbol(token: string) {
    if (disabled) return;
    const textToInsert = token === "Tab" ? "    " : token;
    if (token === "Tab") onTabUsed?.();
    const view = viewRef.current;
    if (view) {
      const { from, to } = view.state.selection.main;
      view.dispatch({
        changes: { from, to, insert: textToInsert },
        selection: { anchor: from + textToInsert.length },
      });
      view.focus();
      return;
    }
    onChange(`${valueRef.current}${textToInsert}`);
  }

  async function handleRunLocalWasm() {
    if (disabled || wasmRunning || wasmAbort.current || language !== "python") return;
    setWasmRunning(true);
    setWasmResult(null);
    const controller = new AbortController();
    wasmAbort.current = controller;
    try {
      const res = await runPythonInBrowserWasm(valueRef.current, {
        english,
        signal: controller.signal,
      });
      setWasmResult(res);
    } finally {
      wasmAbort.current = null;
      setWasmRunning(false);
    }
  }

  const lineCount = value ? value.split("\n").length : 1;

  if (isStrictMobile) {
    const addNote = () => {
      const note = mobileKeypoint.trim();
      if (disabled || !note) return;
      onChange(appendCodeNote(value, language, note));
      setMobileKeypoint("");
    };

    return (
      <div className="ib-v5-card cp-m-code-outline" data-testid="mobile-spoken-reasoning-only">
        <strong>{copy("思路与复杂度", "Approach and complexity")}</strong>
        <p className="ib-v5-section-sub">
          {copy(
            "在手机上补充思路，完整代码请在电脑上编写。记入的要点会作为注释提交。",
            "Add notes on your phone and write code on a computer. Notes are submitted as comments.",
          )}
        </p>
        <div className="cp-m-code-note">
          <input
            type="text"
            className="ib-v5-plugin-scope-input"
            disabled={disabled}
            aria-label={copy("关键复杂度与边界摘要", "Key complexity & boundary note")}
            placeholder={copy("复杂度或边界", "Complexity or limits")}
            enterKeyHint="done"
            value={mobileKeypoint}
            onChange={(ev) => setMobileKeypoint(ev.target.value)}
            onKeyDown={(ev) => {
              if (ev.key !== "Enter" || ev.nativeEvent.isComposing || ev.nativeEvent.keyCode === 229) return;
              ev.preventDefault();
              addNote();
            }}
          />
          <button
            type="button"
            className="ib-v5-btn"
            disabled={disabled || !mobileKeypoint.trim()}
            onClick={addNote}
          >
            {copy("记入要点", "Add note")}
          </button>
        </div>
        {value.trim() ? (
          <div className="cp-m-code-outline-body">
            {value !== (starterCode ?? "") && /(?:^|\n)\s*(?:#|\/\/|--)\s*\S/.test(value) && !disabled ? (
              <div className="cp-m-code-outline-head">
                <span>{copy("已记录思路", "Recorded notes")}</span>
                <div className="cp-m-code-outline-actions">
                  <button
                    type="button"
                    className="ib-v5-btn ib-v5-btn--sm"
                    data-testid="mobile-spoken-outline-undo"
                    onClick={() => {
                      const trimmedEnd = value.replace(/\n+$/, "");
                      const lines = trimmedEnd.split("\n");
                      const lastLine = lines.pop() ?? "";
                      onChange(lines.join("\n"));
                      const cleaned = lastLine.replace(/^\s*(?:#|\/\/|--)\s*/, "").trim();
                      if (cleaned && !mobileKeypoint.trim()) setMobileKeypoint(cleaned);
                    }}
                  >
                    {copy("撤销上条", "Undo last")}
                  </button>
                  <button
                    type="button"
                    className="ib-v5-btn ib-v5-btn--sm"
                    data-testid="mobile-spoken-outline-clear"
                    onClick={() => onChange(starterCode ?? "")}
                  >
                    {copy("清空", "Clear")}
                  </button>
                </div>
              </div>
            ) : null}
            <div ref={previewRef} className="ib-v5-code-card" data-testid="mobile-spoken-outline-preview">
              {value}
            </div>
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div
      className={`cp-mini-ide${fullscreen ? " is-fullscreen" : ""}`}
      data-testid="exam-code-mini-ide"
      data-language={language}
    >
      <div className="cp-mini-ide-toolbar">
        <div className="cp-mini-ide-toolbar-left">
          <span className="cp-mini-ide-dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
          <label className="cp-mini-ide-lang-wrap">
            <span className="sr-only">{copy("编程语言", "Programming language")}</span>
            <select
              className="cp-mini-ide-lang"
              value={language}
              disabled={disabled}
              aria-label={copy("选择代码语言", "Select code language")}
              onChange={(ev) => onLanguageChange(ev.target.value as SupportedCodeLang)}
            >
              {CODE_LANGUAGE_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
          <span className="cp-mini-ide-shortcut-hint">
            Tab = 4 spaces · Ctrl+/ {copy("注释", "comment")}
          </span>
        </div>

        <div className="cp-mini-ide-toolbar-right">
          {language === "python" ? (
            <button
              type="button"
              className="cp-mini-ide-tool-btn"
              disabled={disabled || wasmRunning || !value.trim()}
              data-testid="pyodide-wasm-run-btn"
              onClick={() => void handleRunLocalWasm()}
              title={copy(
                "仅运行可信代码。浏览器的隔离能力有限。每次最多运行 5 秒，代码上限 65536 个字符，输出上限 16 KiB。无法联网安装第三方包。",
                "Run trusted code only. Browser isolation is limited. Each run allows 5 seconds, 65536 characters and 16 KiB of output. Online package installation is unavailable.",
              )}
            >
              <Play size={12} aria-hidden="true" />
              <span>
                {wasmRunning
                  ? copy("本机运行中…", "Running locally…")
                  : copy("在浏览器运行", "Run in browser")}
              </span>
            </button>
          ) : null}
          {wasmRunning ? (
            <button
              type="button"
              className="cp-mini-ide-tool-btn"
              onClick={() => wasmAbort.current?.abort()}
            >
              {copy("停止本机运行", "Stop local run")}
            </button>
          ) : null}
          {extraToolbarSlot}
          {(starterCode || codeSnippet) && (
            <button
              type="button"
              className="cp-mini-ide-tool-btn"
              disabled={disabled}
              data-testid="ide-reset-template-btn"
              onClick={handleResetStarter}
              title={
                starterCode
                  ? copy("重置为题目起始模板", "Reset to starter template")
                  : copy("载入题干代码片段到编辑器", "Load snippet into editor")
              }
            >
              <RotateCcw size={13} aria-hidden="true" />
              <span>
                {starterCode
                  ? copy("重置模板", "Reset template")
                  : copy("载入题干代码", "Load snippet")}
              </span>
            </button>
          )}
          <button
            type="button"
            className="cp-mini-ide-tool-btn"
            data-testid="ide-fullscreen-btn"
            onClick={handleToggleFullscreen}
            aria-pressed={fullscreen}
            title={
              fullscreen
                ? copy("退出全屏 (Esc)", "Exit fullscreen (Esc)")
                : copy("全屏编辑", "Fullscreen editor")
            }
          >
            {fullscreen ? (
              <Minimize2 size={13} aria-hidden="true" />
            ) : (
              <Maximize2 size={13} aria-hidden="true" />
            )}
            <span>{fullscreen ? copy("退出全屏", "Exit") : copy("全屏", "Expand")}</span>
          </button>
        </div>
      </div>

      <div
        className="cp-mini-ide-surface"
        role="region"
        aria-label={ariaLabel || copy("代码编辑器", "Code editor")}
      >
        {supportsCm ? (
          <div ref={hostRef} className="cp-mini-ide-cm-host" />
        ) : (
          <textarea
            className="cp-mini-ide-fallback-textarea"
            rows={14}
            maxLength={30000}
            disabled={disabled}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            aria-label={ariaLabel || copy("我的代码", "My code")}
            placeholder={placeholder}
            value={value}
            onChange={(ev) => onChange(ev.target.value)}
            onKeyDown={(ev) => {
              if (ev.key === "Tab") {
                ev.preventDefault();
                onTabUsed?.();
                const el = ev.currentTarget;
                const s = el.selectionStart ?? value.length;
                const e = el.selectionEnd ?? value.length;
                onChange(`${value.slice(0, s)}    ${value.slice(e)}`);
              }
            }}
          />
        )}
      </div>

      {!disabled && (
        <div
          className="cp-m-code-symbar"
          role="toolbar"
          aria-label={copy("常用编程符号快捷栏", "Mobile code symbol bar")}
          data-testid="mobile-code-symbol-bar"
        >
          {["Tab", "{", "}", "(", ")", "[", "]", ":", "=", "_", "->"].map((sym) => (
            <button
              key={sym}
              type="button"
              className={`cp-m-sym-key cp-tabular${sym === "Tab" ? " is-wide" : ""}`}
              onMouseDown={(ev) => ev.preventDefault()}
              onClick={() => handleInsertSymbol(sym)}
            >
              {sym}
            </button>
          ))}
        </div>
      )}

      {wasmResult ? (
        <div
          className="ib-v5-wasm-box"
          data-testid="pyodide-wasm-output"
          data-wasm-mode={wasmResult.mode}
          style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
        >
          <div className="ib-v5-wasm-head">
            <span className={`ib-v5-prov-badge ${wasmResult.ok ? "is-llm" : "is-oral"}`}>
              {wasmResult.mode === "pyodide_wasm"
                ? copy("本机 Python 运行结果", "Local Python output")
                : copy("代码未执行", "Code not executed")}
            </span>
            <span className="cp-tabular">{wasmResult.summary}</span>
          </div>
          {wasmResult.stdout || wasmResult.stderr ? (
            <pre className="ib-v5-wasm-out">
              {[
                wasmResult.stdout ? `stdout:\n${wasmResult.stdout}` : "",
                wasmResult.stderr ? `stderr:\n${wasmResult.stderr}` : "",
              ]
                .filter(Boolean)
                .join("\n")}
            </pre>
          ) : null}
        </div>
      ) : null}

      <footer className="cp-mini-ide-statusbar" data-testid="ide-status-bar">
        <span className="cp-mini-ide-honest-badge">
          {copy(
            "评分时不运行代码 · 本机仅运行可信代码 · 限时 5 秒 · 隔离能力有限",
            "Grading does not run code · Trusted code only · 5 seconds · Limited isolation",
          )}
        </span>
        <span className="cp-mini-ide-cursor cp-tabular">
          Ln {cursorInfo.line}, Col {cursorInfo.col} · {supportsCm ? cursorInfo.lines : lineCount}{" "}
          {copy("行", "lines")} · {value.length} {copy("字符", "chars")}
        </span>
      </footer>
    </div>
  );
}
