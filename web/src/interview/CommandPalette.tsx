import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { setLocale, useLocale } from "../i18n";
import { Icon, type IconName } from "./kit/Icon";
import { Keycap } from "./kit/TactileControls";
import { usePackCapabilities, type ResolvedPackCapabilities } from "./packCapabilities";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onOpenMemory: () => void;
  onToggleTheme: () => void;
  onReplayWizard?: () => void;
  onReplayTour?: () => void;
  dark: boolean;
  caps?: ResolvedPackCapabilities;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type Focusable = {
  focus: () => void;
  isConnected?: boolean;
};

type RecentChatItem = {
  id: number;
  title?: string;
};

type BankQuestionItem = {
  id: number;
  short_code?: string;
  title: string;
  topic?: string;
  difficulty?: number;
};

type PendingNoteBatch = {
  id: number;
  short_code: string;
  status?: string;
  meta?: {
    company?: string | null;
    level?: string | null;
  };
  items?: Array<{
    id: number;
    title?: string;
    status?: string;
  }>;
};

type PaletteItem = {
  id: string;
  icon: IconName;
  title: string;
  meta: string;
  path?: string;
  keywords?: string;
  run: () => void;
};

type PaletteGroup = {
  id: string;
  label: string;
  items: PaletteItem[];
};

function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" && value !== null && typeof (value as Focusable).focus === "function"
  );
}

export default function CommandPalette({
  open,
  onClose,
  onOpenMemory,
  onToggleTheme,
  onReplayWizard,
  onReplayTour,
  dark,
  caps: capsProp,
}: CommandPaletteProps) {
  const hookCaps = usePackCapabilities();
  const caps = capsProp ?? hookCaps;
  const locale = useLocale();
  const english = locale === "en";
  const navigate = useNavigate();
  const listId = useId();
  const [query, setQuery] = useState("");
  const [resultsQuery, setResultsQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [recentChats, setRecentChats] = useState<RecentChatItem[]>([]);
  const [bankQuestions, setBankQuestions] = useState<BankQuestionItem[]>([]);
  const [pendingNotes, setPendingNotes] = useState<PendingNoteBatch[]>([]);
  const [loading, setLoading] = useState(false);

  const dialogRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const previousFocusRef = useRef<Focusable | null>(null);
  const activeOptionRef = useRef<HTMLDivElement>(null);
  const backdropPointerDownRef = useRef(false);
  const wasOpenRef = useRef(false);
  const searchSeqRef = useRef(0);
  const pendingSeqRef = useRef(0);

  const trimmed = query.trim();

  useLayoutEffect(() => {
    if (open) {
      wasOpenRef.current = true;
      const focused = typeof document !== "undefined" ? document.activeElement : null;
      previousFocusRef.current = isFocusable(focused) ? focused : null;
      inputRef.current?.focus?.();
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false;
      const previous = previousFocusRef.current;
      previousFocusRef.current = null;
      backdropPointerDownRef.current = false;
      setQuery("");
      setResultsQuery("");
      setSelectedId(null);
      setRecentChats([]);
      setBankQuestions([]);
      setLoading(false);
      const otherModal =
        typeof document !== "undefined" && typeof document.querySelector === "function"
          ? document.querySelector('[role="dialog"][aria-modal="true"], dialog[open], .modal-mask')
          : null;
      const canRestore =
        !otherModal ||
        (previous != null &&
          typeof (otherModal as { contains?: (node: unknown) => boolean }).contains ===
            "function" &&
          (otherModal as { contains: (node: unknown) => boolean }).contains(previous));
      if (canRestore && previous && previous.isConnected !== false) {
        previous.focus();
      }
    }
  }, [open]);

  useEffect(() => {
    if (!open || typeof window === "undefined") return;
    function onWindowKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === "Tab") {
        const panel = dialogRef.current;
        if (!panel || typeof panel.querySelectorAll !== "function") return;
        const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
        if (items.length === 0) return;
        const first = items[0];
        const last = items[items.length - 1];
        const active = typeof document !== "undefined" ? document.activeElement : null;
        const insidePanel =
          active !== null &&
          (active === panel ||
            (typeof panel.contains === "function"
              ? panel.contains(active as Node)
              : items.includes(active as HTMLElement)));
        if (!insidePanel) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus?.();
          return;
        }
        if (event.shiftKey) {
          if (active === first || active === panel) {
            event.preventDefault();
            last.focus?.();
          }
        } else if (active === last) {
          event.preventDefault();
          first.focus?.();
        }
      }
    }
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    const seq = ++pendingSeqRef.current;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void api
      .get<{ imports?: PendingNoteBatch[] }>("/bank/imports/pending", controller?.signal)
      .then((res) => {
        if (seq !== pendingSeqRef.current || controller?.signal.aborted) return;
        setPendingNotes(Array.isArray(res?.imports) ? res.imports : []);
      })
      .catch(() => {
        if (seq !== pendingSeqRef.current || controller?.signal.aborted) return;
        setPendingNotes([]);
      });
    return () => {
      controller?.abort();
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const seq = ++searchSeqRef.current;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    const querySuffix = trimmed ? `&q=${encodeURIComponent(trimmed)}` : "";
    setLoading(true);

    const chatsPromise = api
      .get<{ items?: RecentChatItem[] }>(
        `/study/sessions?limit=6${querySuffix}`,
        controller?.signal,
      )
      .then((res) => (Array.isArray(res?.items) ? res.items : []))
      .catch(() => [] as RecentChatItem[]);

    const bankPromise = api
      .get<{ items?: BankQuestionItem[] }>(`/bank?limit=6${querySuffix}`, controller?.signal)
      .then((res) => (Array.isArray(res?.items) ? res.items : []))
      .catch(() => [] as BankQuestionItem[]);

    void Promise.all([chatsPromise, bankPromise]).then(([chats, questions]) => {
      if (seq !== searchSeqRef.current || controller?.signal.aborted) return;
      setRecentChats(chats);
      setBankQuestions(questions);
      setResultsQuery(trimmed);
      setLoading(false);
    });

    return () => {
      controller?.abort();
    };
  }, [open, trimmed]);

  const groups = useMemo<PaletteGroup[]>(() => {
    const kw = trimmed.toLowerCase();
    const destination = (path: string) => ({ path, run: () => navigate(path) });

    const quickCommands: PaletteItem[] = [
      {
        id: "cmd-new-chat",
        icon: "plus",
        title: english ? "New chat" : "新建对话",
        meta: english ? "Chat workspace" : "聊天工作台",
        keywords: "新建对话 伴学对话 new chat conversation start 聊天 对话",
        run: () => navigate("/chat?new=1"),
      },
      {
        id: "cmd-mock-interview",
        icon: "sparkles",
        title: english ? "Start mock interview" : "开始模拟面试",
        meta: english ? "Mock skill" : "模拟面试",
        keywords: "开始模拟面试 start mock interview 模拟 面试 skill",
        run: () => navigate("/chat?skill=mock"),
      },
      {
        id: "cmd-memory-review",
        icon: "memory",
        title: english ? "Open memory review" : "打开记忆审核",
        meta: english ? "Session memory" : "会话记忆",
        keywords: "打开记忆审核 open memory review 记忆 审核",
        run: () => onOpenMemory(),
      },
      ...(caps.isConsulting
        ? [
            {
              id: "cmd-consulting-case",
              icon: "sparkles" as IconName,
              title: english ? "Case study practice" : "Case 案例演练",
              meta: english ? "MECE & Sizing" : "MECE 拆解",
              keywords: "case 案例演练 mece 盈利能力 市场估算 market sizing consulting",
              run: () => navigate("/chat?skill=case"),
            },
            {
              id: "cmd-consulting-pei",
              icon: "user" as IconName,
              title: english ? "PEI behavioral interview" : "PEI 行为面",
              meta: english ? "Leadership probe" : "领导力追问",
              keywords: "pei 行为面 领导力 个人贡献 behavioral consulting",
              run: () => navigate("/chat?skill=pei"),
            },
          ]
        : []),
      {
        id: "cmd-hub-library",
        icon: "book",
        title: caps.canRepoScan
          ? english ? "Open Library & Question Bank" : "资料库与题库"
          : english ? "Open Library & Case Bank" : "资料库与案例库",
        meta: english ? "Library" : "资料库",
        keywords: "资料库与案例库 资料库与题库 题库与资料 资料库 案例库 题库 错题本 笔记 播客 library bank materials wrongbook notes podcasts",
        ...destination("/library"),
      },
      {
        id: "cmd-hub-exam",
        icon: "target",
        title: caps.canCodeIde
          ? english ? "Open Timed Exam & Coding Assessment" : "进入严肃测评（语音模拟面 / 限时代码定级考）"
          : english ? "Open Case Assessment (Voice & Timed Case)" : "进入案例测评（语音模拟面 / 限时案例推演）",
        meta: english ? "Exam" : "严肃测评",
        keywords: caps.canCodeIde
          ? "严肃测评 严肃考核场 exam wasm pyodide 闭卷 定级 能力雷达"
          : "严肃测评 案例测评 exam case 闭卷 定级 能力雷达",
        ...destination("/exam"),
      },
      {
        id: "cmd-hub-twin",
        icon: "user",
        title: english ? "Open Prep Dossier & JD Battleground" : "打开备战档案与 JD 战场（1/3/10m 讲述稿）",
        meta: english ? "Prep Dossier" : "备战档案",
        keywords: "备战档案 数字分身 twin jd 讲述稿 30问",
        ...destination("/twin"),
      },
      ...(caps.canRepoScan
        ? [
            {
              id: "cmd-hub-devices",
              icon: "terminal" as IconName,
              title: english ? "Open Local Devices & Pairing" : "打开本地设备与配对",
              meta: english ? "Settings" : "设置与设备",
              keywords: "本地设备 配对 daemon pair device settings devices",
              ...destination("/settings?tab=devices"),
            },
            {
              id: "cmd-hub-plugins",
              icon: "settings" as IconName,
              title: english ? "Open Plugins & Local Edge" : "打开能力包与本地插件",
              meta: english ? "Plugins" : "本地插件",
              keywords: "插件 plugins mcp edge 本地电脑 配对",
              ...destination("/plugins"),
            },
          ]
        : []),
      {
        id: "cmd-llm-test",
        icon: "model",
        title: english ? "Test LLM connection" : "测试 LLM 连通性",
        meta: english ? "Model settings" : "模型设置",
        keywords: "测试 llm 连通性 test llm connection model 模型 测试 settings 设置",
        run: () => navigate("/settings?testLlm=1"),
      },
      {
        id: "cmd-toggle-theme",
        icon: dark ? "sun" : "moon",
        title: english ? "Switch light/dark theme" : "切换深色/浅色主题",
        meta: dark
          ? english
            ? "Switch to light"
            : "切换至浅色"
          : english
            ? "Switch to dark"
            : "切换至深色",
        keywords: "切换深色/浅色主题 switch light/dark theme dark light 主题 深色 浅色 外观",
        run: () => onToggleTheme(),
      },
      {
        id: "cmd-switch-language",
        icon: "sliders",
        title: english ? "Switch language" : "切换中/英文",
        meta: english ? "Chinese (Simplified)" : "English",
        keywords: "切换中/英文 switch language locale zh en 语言 中英文",
        run: () => setLocale(locale === "en" ? "zh-CN" : "en"),
      },
      ...(onReplayTour
        ? [
            {
              id: "cmd-replay-tour",
              icon: "target" as IconName,
              title: english ? "Replay interactive product tour" : "重播 5 步界面导览",
              meta: english ? "Spotlight guide" : "交互导览",
              keywords: "重播导览 界面导览 tour spotlight guide 新手 引导",
              run: () => onReplayTour(),
            },
          ]
        : []),
      ...(onReplayWizard
        ? [
            {
              id: "cmd-replay-wizard",
              icon: "sparkles" as IconName,
              title: english ? "Replay setup wizard" : "重新打开新手向导",
              meta: english ? "Setup wizard" : "新手向导",
              keywords: "新手向导 onboarding wizard 岗位校准 模型配置 重播",
              run: () => onReplayWizard(),
            },
          ]
        : []),
    ];

    const filteredCommands = kw
      ? quickCommands.filter((item) =>
          [item.title, item.meta, item.path && `· ${item.path}`, item.keywords]
            .filter(Boolean).join(" ").toLowerCase().includes(kw),
        )
      : quickCommands;

    const remoteFresh = resultsQuery === trimmed;
    const chatItems: PaletteItem[] = (remoteFresh ? recentChats : []).slice(0, 6).map((item) => ({
      id: `chat-${item.id}`,
      icon: "chat",
      title: item.title || (english ? "Untitled conversation" : "未命名对话"),
      meta: english ? "Recent chat" : "最近对话",
      run: () => navigate(`/chat/${item.id}`),
    }));

    const questionItems: PaletteItem[] = (remoteFresh ? bankQuestions : []).slice(0, 6).map((item) => ({
      id: `question-${item.id}`,
      icon: "book",
      title: item.title,
      meta: [item.topic, item.difficulty ? `L${item.difficulty}` : ""].filter(Boolean).join(" · "),
      run: () => navigate(`/library/questions?q=${encodeURIComponent(item.title)}`),
    }));

    const filteredPendingNotes = (
      kw
        ? pendingNotes.filter((batch) => {
            const haystack = [
              batch.short_code,
              batch.meta?.company ?? "",
              batch.meta?.level ?? "",
              ...(Array.isArray(batch.items) ? batch.items.map((item) => item.title ?? "") : []),
            ]
              .join(" ")
              .toLowerCase();
            return haystack.includes(kw);
          })
        : pendingNotes
    ).slice(0, 6);

    const noteItems: PaletteItem[] = filteredPendingNotes.map((batch) => {
      const draftCount = Array.isArray(batch.items)
        ? batch.items.filter((item) => !item.status || item.status === "DRAFT").length
        : 0;
      const countText = english ? `${draftCount} pending` : `${draftCount} 道待审`;
      return {
        id: `note-${batch.id}`,
        icon: "file",
        title: batch.meta?.company
          ? `${batch.meta.company} · ${batch.short_code}`
          : batch.short_code,
        meta: [batch.meta?.level ?? "", countText].filter(Boolean).join(" · "),
        run: () => navigate(`/library/notes?batch=${batch.id}`),
      };
    });

    const allGroups: PaletteGroup[] = [
      {
        id: "commands",
        label: english ? "Quick commands" : "快捷命令",
        items: filteredCommands,
      },
      {
        id: "chats",
        label: english ? "Recent chats" : "最近对话",
        items: chatItems,
      },
      {
        id: "questions",
        label: english ? "Bank questions" : "题库题目",
        items: questionItems,
      },
      {
        id: "notes",
        label: english ? "Pending interview notes" : "待审核面经",
        items: noteItems,
      },
    ];

    return allGroups.filter((group) => group.items.length > 0);
  }, [
    trimmed,
    resultsQuery,
    english,
    locale,
    dark,
    recentChats,
    bankQuestions,
    pendingNotes,
    navigate,
    onOpenMemory,
    onToggleTheme,
    onReplayWizard,
    onReplayTour,
    caps.canRepoScan,
    caps.canCodeIde,
    caps.isConsulting,
  ]);

  const flatItems = useMemo(() => groups.flatMap((group) => group.items), [groups]);
  const foundIndex = selectedId ? flatItems.findIndex((item) => item.id === selectedId) : -1;
  const activeIndex = flatItems.length === 0 ? -1 : foundIndex >= 0 ? foundIndex : 0;
  const activeItem = activeIndex >= 0 ? flatItems[activeIndex] : undefined;
  const optionId = (id: string) => `${listId}-${id}`;
  const activeDescendantId = activeItem ? optionId(activeItem.id) : undefined;

  useLayoutEffect(() => {
    if (open) {
      activeOptionRef.current?.scrollIntoView?.({ block: "nearest" });
    }
  }, [activeDescendantId, open]);

  function executeItem(item: PaletteItem) {
    onClose();
    item.run();
  }

  function onInputKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent?.isComposing || event.keyCode === 229) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (flatItems.length === 0) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      const nextIndex = (activeIndex + step + flatItems.length) % flatItems.length;
      setSelectedId(flatItems[nextIndex].id);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (activeItem) {
        executeItem(activeItem);
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation?.();
      onClose();
    }
  }

  if (!open) return null;

  return (
    <div
      className="cp-cmdk-backdrop"
      onMouseDown={(event) => {
        backdropPointerDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose =
          !event || (backdropPointerDownRef.current && event.target === event.currentTarget);
        backdropPointerDownRef.current = false;
        if (shouldClose) onClose();
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="cp-cmdk-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={english ? "Command palette" : "快捷命令面板"}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="cp-cmdk-header">
          <span className="cp-cmdk-search-icon" aria-hidden="true">
            <Icon name="search" size={16} />
          </span>
          <input
            ref={inputRef}
            className="cp-cmdk-input"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setSelectedId(null);
            }}
            onKeyDown={onInputKeyDown}
            role="combobox"
            aria-label={
              english
                ? "Search commands, chats, questions, and notes"
                : "搜索命令、对话、题目与面经"
            }
            aria-autocomplete="list"
            aria-controls={listId}
            aria-expanded={true}
            aria-activedescendant={activeDescendantId}
            placeholder={
              english
                ? "Search or type a command…"
                : "搜索命令、对话、题目与面经…"
            }
          />
          <button
            type="button"
            className="cp-cmdk-close"
            onClick={onClose}
            aria-label={english ? "Close command palette" : "关闭快捷命令面板"}
          >
            <Keycap aria-hidden="true">ESC</Keycap>
            <Icon name="close" size={19} className="cp-cmdk-close-icon" />
          </button>
        </div>

        <div className="cp-cmdk-body">
          {loading && (
            <p className="cp-cmdk-status" role="status">
              {english ? "Searching library & notes…" : "正在检索个人资料…"}
            </p>
          )}
          {!loading && flatItems.length === 0 && (
            <div className="cp-cmdk-empty" role="status">
              {english ? "No matching commands or records" : "未找到匹配的命令或记录"}
            </div>
          )}
          <div
            className="cp-cmdk-listbox"
            role="listbox"
            id={listId}
            aria-label={english ? "Command palette results" : "命令面板结果"}
          >
            {groups.map((group) => (
              <div className="cp-cmdk-group" data-group={group.id} role="group" aria-label={group.label} key={group.id}>
                <div className="cp-cmdk-group-title" aria-hidden="true">
                  {group.label}
                </div>
                {group.items.map((item) => {
                  const selected = item.id === activeItem?.id;
                  return (
                    <div
                      key={item.id}
                      id={optionId(item.id)}
                      ref={selected ? activeOptionRef : null}
                      className={selected ? "cp-cmdk-option is-active" : "cp-cmdk-option"}
                      role="option"
                      aria-selected={selected}
                      onMouseMove={() => {
                        if (selectedId !== item.id) setSelectedId(item.id);
                      }}
                      onClick={() => executeItem(item)}
                    >
                      <span className="cp-cmdk-option-icon" aria-hidden="true">
                        <Icon name={item.icon} size={15} />
                      </span>
                      <span className="cp-cmdk-option-title">{item.title}</span>
                      {item.meta && (
                        <span className="cp-cmdk-option-meta">
                          {item.meta}
                          {item.path && <span className="cp-cmdk-path"> · {item.path}</span>}
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </div>

        <footer className="cp-cmdk-footer">
          <span>
            <Keycap aria-hidden="true">↑↓</Keycap> {english ? "Select" : "选择"}
          </span>
          <span>
            <Keycap aria-hidden="true">↵</Keycap> {english ? "Open" : "执行"}
          </span>
          <span>
            <Keycap aria-hidden="true">ESC</Keycap> {english ? "Close" : "关闭"}
          </span>
        </footer>
      </div>
    </div>
  );
}
