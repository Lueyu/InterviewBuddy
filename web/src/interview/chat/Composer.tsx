import { useIsMobile } from "../mobile/useMobileViewport";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
  type MutableRefObject,
  type ReactNode,
} from "react";
import {
  BookOpen,
  Brain,
  Briefcase,
  ClipboardCheck,
  FileText,
  FolderGit2,
  FolderOpen,
  Image as ImageIcon,
  Link2,
  Pin,
  Sparkles,
  X,
  Zap,
} from "lucide-react";
import { normalizeError } from "../../api/client";
import type { PairedDeviceItem } from "../../api/devices";
import { useLocale, useT } from "../../i18n";
import { ComposerSwallowDoodle } from "../kit/ConsoleArtwork";
import { Icon as KitIcon } from "../kit/Icon";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import { usePackCapabilities } from "../packCapabilities";
import { AddContextPopover } from "./AddContextPopover";
import {
  BUILTIN_SKILLS,
  getDefaultSkillParams,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import type { InspectorTab } from "./ContextInspector";
import { ModelPickerButton } from "./ModelPickerButton";
import {
  roles,
  type ActiveExamFocus,
  type AuthorizedFolderMeta,
  type ContextAttachment,
  type Intent,
  type InterviewerPressure,
  type ModelOption,
  type Role,
  type ThinkingMode,
  type Workflow,
} from "./model";
import { SkillIcon, SkillLauncherPopover, type StudySummonRequest } from "./SkillLauncherPopover";

export type ComposerMode = "chat" | "practice" | "mock";

interface MockComposerMode {
  active: boolean;
  stageIndex: number;
  totalStages: number;
  stageName: string;
  draftSaved: boolean;
  submitLabel: string;
}

const HIGHER_MODAL_SELECTOR =
  'dialog[open], .cp-cmdk-dialog, .cp-dialog-panel, .ia-drawer, .modal-mask, .ia-inspector[aria-modal="true"], .cp-tc-drawer';

function hasHigherModal(): boolean {
  return (
    typeof document !== "undefined" &&
    typeof document.querySelector === "function" &&
    Boolean(document.querySelector(HIGHER_MODAL_SELECTOR))
  );
}

type PaletteAction = {
  key: string;
  run: () => void;
};

function isImageFile(file: File): boolean {
  return /^image\//i.test(file.type) || /\.(png|jpe?g|webp|gif)$/i.test(file.name);
}

function renderContextIcon(kind: ContextAttachment["kind"]) {
  switch (kind) {
    case "url":
      return <Link2 size={12} aria-hidden="true" />;
    case "question":
      return <Sparkles size={12} aria-hidden="true" />;
    case "project":
      return <FolderGit2 size={12} aria-hidden="true" />;
    case "local_folder":
      return <FolderOpen size={12} aria-hidden="true" />;
    case "exam":
      return <ClipboardCheck size={12} aria-hidden="true" />;
    case "jd":
      return <Briefcase size={12} aria-hidden="true" />;
    case "note":
      return <BookOpen size={12} aria-hidden="true" />;
    default:
      return <FileText size={12} aria-hidden="true" />;
  }
}

export default function Composer({
  input,
  put,
  role,
  selectRole,
  palette,
  togglePalette,
  start,
  open,
  status,
  send,
  disabled,
  submitting = false,
  running,
  interrupt,
  onToggleExam,
  onStartMock,
  placeholderOverride,
  mockMode,
  activeExamFocus,
  onClearExamFocus,
  onReturnToExamReport,
  textareaRef,
  attachments = [],
  onAddFiles,
  onRemoveFile,
  fileInputRef,
  activeSkill: controlledSkill,
  activeSkills: controlledSkills,
  availableSkills: availableSkillsProp,
  skillParams: controlledSkillParams,
  skillParamsById: controlledSkillParamsById,
  onSelectSkill,
  onRemoveSkill,
  onClearSkill,
  onChangeSkillParam,
  authorizedFolder,
  onAuthorizeFolder,
  onRevokeFolder,
  folderAuthorizing = false,
  contextAttachments = [],
  onAddContext,
  onRemoveContext,
  onTogglePinContext,
  selectedModel: controlledModel,
  onSelectModel,
  sessionId,
  sessionModelId,
  thinkingMode = "enabled",
  onChangeThinkingMode,
  showPaperSwallow = false,
  hasPendingQuote = false,
  topSlot,
  canRepoScan,
  canCaseExhibit,
  canPptxRedaction,
  liveDevices = [],
  onOpenStudyPane,
  onOpenVoiceCompanion,
}: {
  input: string;
  put: (text: string) => void;
  role: Role | null;
  selectRole: (role: Role | null) => void;
  palette: boolean;
  togglePalette: (open: boolean) => void;
  start: (id: Workflow) => void;
  open: (intent: Intent) => void;
  status?: string;
  send: () => void;
  disabled: boolean;
  submitting?: boolean;
  running: boolean;
  interrupt: () => void;
  mode?: ComposerMode;
  onModeChange?: (mode: ComposerMode) => void;
  pressure?: InterviewerPressure;
  inspectorOpen?: boolean;
  inspectorTab?: InspectorTab;
  onTogglePressure?: () => void;
  onOpenMemory?: () => void;
  examActive?: boolean;
  onToggleExam?: () => void;
  onStartMock?: () => void;
  placeholderOverride?: string;
  mockMode?: MockComposerMode;
  activeExamFocus?: ActiveExamFocus | null;
  onClearExamFocus?: () => void;
  onReturnToExamReport?: () => void;
  textareaRef?: MutableRefObject<HTMLTextAreaElement | null>;
  attachments?: File[];
  onAddFiles?: (files: File[]) => void;
  onRemoveFile?: (index: number) => void;
  fileInputRef?: MutableRefObject<HTMLInputElement | null>;
  activeSkill?: BuiltinSkillSpec | null;
  activeSkills?: BuiltinSkillSpec[];
  availableSkills?: readonly BuiltinSkillSpec[];
  skillParams?: Record<string, string>;
  skillParamsById?: Record<string, Record<string, string>>;
  onSelectSkill?: (skill: BuiltinSkillSpec) => void;
  onRemoveSkill?: (skillId: string) => void;
  onClearSkill?: () => void;
  onChangeSkillParam?: (key: string, value: string, skillId?: string) => void;
  authorizedFolder?: AuthorizedFolderMeta | null;
  onAuthorizeFolder?: (files: File[]) => Promise<void>;
  onRevokeFolder?: () => void | Promise<void>;
  folderAuthorizing?: boolean;
  contextAttachments?: ContextAttachment[];
  onAddContext?: (item: ContextAttachment) => void;
  onRemoveContext?: (id: string) => void;
  onTogglePinContext?: (id: string) => void;
  selectedModel?: ModelOption | null;
  onSelectModel?: (model: ModelOption | null) => void;
  sessionId?: number;
  sessionModelId?: string | null;
  thinkingMode?: ThinkingMode;
  onChangeThinkingMode?: (mode: ThinkingMode) => void;
  showPaperSwallow?: boolean;
  hasPendingQuote?: boolean;
  topSlot?: ReactNode;
  canRepoScan?: boolean;
  canCaseExhibit?: boolean;
  canPptxRedaction?: boolean;
  liveDevices?: readonly PairedDeviceItem[];
  onOpenStudyPane?: (opts?: StudySummonRequest) => void;
  onOpenVoiceCompanion?: () => void;
}) {
  const t = useT();
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const mobile = useIsMobile();
  const packCaps = usePackCapabilities();
  const effectiveRepoScan = canRepoScan ?? packCaps.canRepoScan;
  const effectiveCaseExhibit = canCaseExhibit ?? packCaps.canCaseExhibit;
  const effectivePptxRedaction = canPptxRedaction ?? packCaps.canPptxRedaction;

  const localTextarea = useRef<HTMLTextAreaElement | null>(null);
  const localFileInput = useRef<HTMLInputElement | null>(null);
  const localFolderInput = useRef<HTMLInputElement | null>(null);
  const composerAnchorRef = useRef<HTMLDivElement>(null);
  const skillPopoverRef = useRef<HTMLElement>(null);
  const skillsTriggerRef = useRef<HTMLButtonElement>(null);
  const addContextPopoverRef = useRef<HTMLElement>(null);
  const plusTriggerRef = useRef<HTMLButtonElement>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const prevPaletteRef = useRef(palette);
  const composingRef = useRef(false);
  const mentionRange = useRef<{ start: number; end: number } | null>(null);

  const [activeIndex, setActiveIndex] = useState(0);
  const [navigated, setNavigated] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [addContextOpen, setAddContextOpen] = useState(false);
  const [mentionMode, setMentionMode] = useState(false);
  const [slashDismissed, setSlashDismissed] = useState(false);
  const [localSkills, setLocalSkills] = useState<BuiltinSkillSpec[]>([]);
  const [localSkillParamsById, setLocalSkillParamsById] = useState<Record<string, Record<string, string>>>({});
  const [localModel, setLocalModel] = useState<ModelOption | null>(null);
  const [folderWarning, setFolderWarning] = useState("");
  const [voiceRecording, setVoiceRecording] = useState(false);

  const activeSkills: BuiltinSkillSpec[] = useMemo(() => {
    if (controlledSkills !== undefined) return controlledSkills;
    if (controlledSkill !== undefined) return controlledSkill ? [controlledSkill] : [];
    return localSkills;
  }, [controlledSkills, controlledSkill, localSkills]);
  const activeSkill = activeSkills[0] ?? null;
  const activeSkillIdSet = useMemo(() => new Set(activeSkills.map((s) => s.id)), [activeSkills]);
  const attachedContextIdSet = useMemo(
    () => new Set(contextAttachments.map((c) => c.id)),
    [contextAttachments],
  );
  const skillParamsById = useMemo(() => {
    if (controlledSkillParamsById !== undefined) return controlledSkillParamsById;
    if (controlledSkillParams !== undefined && activeSkill) {
      return { [activeSkill.id]: controlledSkillParams };
    }
    return localSkillParamsById;
  }, [controlledSkillParamsById, controlledSkillParams, activeSkill, localSkillParamsById]);
  const selectedModel = controlledModel !== undefined ? controlledModel : localModel;
  const handleModelSelect = onSelectModel ?? setLocalModel;

  const hasImageAttachment = useMemo(
    () =>
      attachments.some(isImageFile) ||
      contextAttachments.some((c) => c.kind === "file" && c.isImage),
    [attachments, contextAttachments],
  );

  const hasSendableContent =
    Boolean(input.trim()) ||
    attachments.length > 0 ||
    contextAttachments.length > 0 ||
    Boolean(authorizedFolder) ||
    activeSkills.length > 0 ||
    hasPendingQuote;

  function triggerFilePicker(accept?: string) {
    const el = fileInputRef?.current ?? localFileInput.current;
    if (!el) return;
    if (accept) {
      el.accept = accept;
    }
    el.click?.();
  }

  function triggerFolderPicker() {
    setFolderWarning("");
    localFolderInput.current?.click?.();
  }

  function handlePaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    if (!onAddFiles || disabled || running) return;
    const items = event.clipboardData?.items;
    if (!items?.length) return;
    const pastedFiles: File[] = [];
    for (let i = 0; i < items.length; i += 1) {
      const it = items[i];
      if (it.kind === "file") {
        const f = it.getAsFile();
        if (f) pastedFiles.push(f);
      }
    }
    if (pastedFiles.length > 0) {
      event.preventDefault();
      onAddFiles(pastedFiles);
    }
  }

  function handleDragOver(event: DragEvent<HTMLFormElement>) {
    if (!onAddFiles || disabled || running) return;
    event.preventDefault();
    if (!dragActive) setDragActive(true);
  }

  function handleDragLeave(event: DragEvent<HTMLFormElement>) {
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
    setDragActive(false);
  }

  function handleDrop(event: DragEvent<HTMLFormElement>) {
    if (!onAddFiles || disabled || running) return;
    event.preventDefault();
    setDragActive(false);
    const dropped = Array.from(event.dataTransfer?.files ?? []);
    if (dropped.length > 0) {
      onAddFiles(dropped);
    }
  }

  const slash = /^\/([a-z\u4e00-\u9fff]*)$/i.exec(input.trim());
  const slashQuery = slash?.[1].toLowerCase() ?? "";
  const slashActive = Boolean(slash) && !slashDismissed;
  const skillOpen = palette || slashActive;
  const contextOpen = addContextOpen;

  const studySummonVisible =
    effectiveRepoScan &&
    Boolean(onOpenStudyPane) &&
    (!slashQuery ||
      "study".startsWith(slashQuery) ||
      "curriculum".startsWith(slashQuery) ||
      "精讲".includes(slashQuery) ||
      "抽查".includes(slashQuery));

  const skillCatalog = availableSkillsProp ?? BUILTIN_SKILLS;
  const visibleSkills = useMemo(() => {
    if (!slashQuery) return skillCatalog;
    return skillCatalog.filter(
      (skill) =>
        skill.id.includes(slashQuery) ||
        skill.command.slice(1).toLowerCase().startsWith(slashQuery) ||
        skill.titleZh.toLowerCase().includes(slashQuery) ||
        skill.titleEn.toLowerCase().includes(slashQuery),
    );
  }, [slashQuery, skillCatalog]);

  const matchingRoles = useMemo(() => {
    if (!slashQuery) return [];
    const skillIds = new Set(visibleSkills.map((s) => s.id as string));
    return roles.filter(
      (item) => item.id.startsWith(slashQuery) && !skillIds.has(item.id),
    );
  }, [slashQuery, visibleSkills]);

  const selected = roles.find((item) => item.id === role);
  const idleMobile = mobile && !input && !hasSendableContent && !submitting && !running &&
    !selected && !activeExamFocus && !onReturnToExamReport && !mockMode?.active && !status && !voiceRecording &&
    !folderWarning && !placeholderOverride;

  const slashRef = useRef(slash);
  slashRef.current = slash;
  const putRef = useRef(put);
  putRef.current = put;
  const togglePaletteRef = useRef(togglePalette);
  togglePaletteRef.current = togglePalette;

  const MAX_COMPOSER_HEIGHT = 200;

  useLayoutEffect(() => {
    const syncHeight = () => {
      const el = localTextarea.current;
      if (!el || !el.style) return;
      el.style.height = "auto";
      const scrollHeight = el.scrollHeight;
      if (typeof scrollHeight === "number" && scrollHeight > 0) {
        const computedStyle =
          typeof window !== "undefined" && typeof window.getComputedStyle === "function"
            ? window.getComputedStyle(el)
            : null;
        const parsedLine = computedStyle ? parseFloat(computedStyle.lineHeight) : NaN;
        const parsedPadTop = computedStyle ? parseFloat(computedStyle.paddingTop) : NaN;
        const parsedPadBottom = computedStyle ? parseFloat(computedStyle.paddingBottom) : NaN;
        const lineHeight = Number.isFinite(parsedLine) && parsedLine > 0 ? parsedLine : 22;
        const padY =
          (Number.isFinite(parsedPadTop) ? parsedPadTop : 4) +
          (Number.isFinite(parsedPadBottom) ? parsedPadBottom : 4);
        const cssLimit = parseFloat(computedStyle?.maxHeight || "");
        const maxHeight = Math.min(
          MAX_COMPOSER_HEIGHT,
          Math.round(lineHeight * 8 + padY),
          Number.isFinite(cssLimit) && cssLimit > 0 ? cssLimit : Infinity,
        );
        const clamped = Math.min(scrollHeight, maxHeight);
        el.style.height = `${clamped}px`;
        el.style.overflowY = scrollHeight > maxHeight ? "auto" : "hidden";
        if (el === document.activeElement && el.selectionStart === input.length && scrollHeight > maxHeight) {
          el.scrollTop = el.scrollHeight;
        }
      } else {
        el.style.height = "";
        el.style.overflowY = "hidden";
      }
    };
    syncHeight();
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    window.addEventListener("resize", syncHeight);
    window.visualViewport?.addEventListener?.("resize", syncHeight);
    return () => {
      window.removeEventListener?.("resize", syncHeight);
      window.visualViewport?.removeEventListener?.("resize", syncHeight);
    };
  }, [input, mobile, idleMobile, placeholderOverride, activeSkills.length, mockMode?.active]);

  useEffect(() => {
    setActiveIndex(0);
    setNavigated(false);
  }, [skillOpen, slashQuery]);

  useEffect(() => {
    if (palette && !prevPaletteRef.current) {
      setAddContextOpen(false);
      localTextarea.current?.focus?.();
    }
    prevPaletteRef.current = palette;
  }, [palette]);

  // Baseline #3: Document-level pointerdown click-outside dismissal for both popovers
  useEffect(() => {
    if (
      (!skillOpen && !contextOpen) ||
      typeof document === "undefined" ||
      typeof document.addEventListener !== "function"
    ) {
      return;
    }
    const onPointerDown = (event: Event) => {
      const target = event.target as Node | null;
      const isInside = (el: HTMLElement | null) =>
        Boolean(
          el &&
            target &&
            (el === target || (typeof el.contains === "function" && el.contains(target))),
        );

      if (skillOpen && !isInside(skillPopoverRef.current) && !isInside(skillsTriggerRef.current)) {
        togglePaletteRef.current(false);
        setSlashDismissed(true);
      }
      if (
        contextOpen &&
        !isInside(addContextPopoverRef.current) &&
        !isInside(plusTriggerRef.current)
      ) {
        setAddContextOpen(false);
        setMentionMode(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [skillOpen, contextOpen]);

  // Window Escape handler respecting modal z-index stacking
  useEffect(() => {
    if (
      (!skillOpen && !contextOpen) ||
      typeof window === "undefined" ||
      typeof window.addEventListener !== "function"
    ) {
      return;
    }
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (hasHigherModal()) return;
      if (event.key !== "Escape") return;
      event.preventDefault?.();
      if (skillOpen) {
        if (slashRef.current) putRef.current("");
        togglePaletteRef.current(false);
        setSlashDismissed(true);
      }
      if (contextOpen) {
        setAddContextOpen(false);
        setMentionMode(false);
      }
      localTextarea.current?.focus?.();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener?.("keydown", onKeyDown);
  }, [skillOpen, contextOpen]);

  function focusTextarea() {
    localTextarea.current?.focus?.();
  }

  function closeSkillPopover() {
    if (slash) put("");
    togglePalette(false);
    setSlashDismissed(true);
  }

  function closeContextPopover() {
    setAddContextOpen(false);
    setMentionMode(false);
  }

  function updateMention(value: string, cursor: number | null) {
    if (composingRef.current || cursor == null || !onAddContext) return;
    // A command token at a whitespace boundary, never the @ inside an email.
    if (value[cursor - 1] !== "@" || (cursor > 1 && !/\s/.test(value[cursor - 2]))) return;
    if (cursor < value.length && !/\s/.test(value[cursor])) return;
    mentionRange.current = { start: cursor - 1, end: cursor };
    togglePalette(false);
    setMentionMode(true);
    setAddContextOpen(true);
  }

  function mountProject(item: ContextAttachment) {
    onAddContext?.(item);
    const range = mentionRange.current;
    if (range && input.slice(range.start, range.end) === "@") {
      put(input.slice(0, range.start) + input.slice(range.end));
    }
    mentionRange.current = null;
    setMentionMode(false);
    if (item.kind !== "local_folder") {
      closeContextPopover();
      focusTextarea();
    }
  }

  function mountSkill(skill: BuiltinSkillSpec) {
    if (slash) {
      put("");
      closeSkillPopover();
    }
    if (onSelectSkill) {
      onSelectSkill(skill);
    } else {
      setLocalSkills((prev) =>
        prev.some((s) => s.id === skill.id)
          ? prev.filter((s) => s.id !== skill.id)
          : [...prev, skill],
      );
      setLocalSkillParamsById((prev) =>
        prev[skill.id] ? prev : { ...prev, [skill.id]: getDefaultSkillParams(skill) },
      );
      if (skill.id === "exam") {
        if (onToggleExam) onToggleExam();
        else open("exam");
      } else if (skill.id === "grill" && localSkillParamsById[skill.id]?.mode === "mock") {
        if (onStartMock) onStartMock();
        else start("mock");
      } else if (skill.panelIntent) {
        open(skill.panelIntent);
      }
    }
    focusTextarea();
  }

  function removeMountedSkill(skillId: string) {
    if (onRemoveSkill) {
      onRemoveSkill(skillId);
    } else if (onClearSkill && activeSkills.length <= 1) {
      onClearSkill();
    } else {
      setLocalSkills((prev) => prev.filter((s) => s.id !== skillId));
    }
    focusTextarea();
  }

  function clearAllMountedSkills() {
    if (onClearSkill) onClearSkill();
    else {
      setLocalSkills([]);
      setLocalSkillParamsById({});
    }
    focusTextarea();
  }

  function changeSkillParam(skillId: string, key: string, value: string) {
    if (onChangeSkillParam) onChangeSkillParam(key, value, skillId);
    else {
      setLocalSkillParamsById((prev) => ({
        ...prev,
        [skillId]: { ...(prev[skillId] ?? {}), [key]: value },
      }));
    }
  }

  function pickRole(id: Role) {
    selectRole(id);
    closeSkillPopover();
    if (id === "exam") open("exam");
    focusTextarea();
  }

  function launchStudyPane(opts?: StudySummonRequest) {
    if (slash || /^\/(study|curriculum|精讲)\s*$/i.test(input.trim())) {
      put("");
    }
    closeSkillPopover();
    onOpenStudyPane?.(opts ?? { tab: "read" });
  }

  function isDirectStudyCommand(rawText: string): boolean {
    return (
      effectiveRepoScan &&
      Boolean(onOpenStudyPane) &&
      /^\/(study|curriculum|精讲)\s*$/i.test(rawText.trim())
    );
  }

  const paletteActions: PaletteAction[] = [
    ...visibleSkills.map((skill) => ({
      key: `skill:${skill.id}`,
      run: () => mountSkill(skill),
    })),
    ...matchingRoles.map((item) => ({
      key: `role:${item.id}`,
      run: () => pickRole(item.id),
    })),
    ...(studySummonVisible
      ? [
          {
            key: "workbench:study",
            run: () => launchStudyPane({ tab: "read" }),
          },
        ]
      : []),
  ];

  const safeIndex =
    paletteActions.length > 0 ? Math.min(activeIndex, paletteActions.length - 1) : 0;

  optionRefs.current.length = paletteActions.length;

  useEffect(() => {
    if (skillOpen && navigated) {
      optionRefs.current[safeIndex]?.scrollIntoView?.({ block: "nearest" });
    }
  }, [skillOpen, navigated, safeIndex]);

  function inputKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.keyCode === 229 ||
      event.nativeEvent?.isComposing ||
      event.nativeEvent?.keyCode === 229
    ) {
      return;
    }

    if (skillOpen && paletteActions.length > 0) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setNavigated(true);
        setActiveIndex((idx) => (idx + 1) % paletteActions.length);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setNavigated(true);
        setActiveIndex((idx) => (idx - 1 + paletteActions.length) % paletteActions.length);
        return;
      }
    }

    if (event.key === "Escape" && (skillOpen || contextOpen)) {
      event.preventDefault();
      if (skillOpen) closeSkillPopover();
      if (contextOpen) closeContextPopover();
      return;
    }

    if (event.key !== "Enter" || event.shiftKey) return;
    event.preventDefault();
    if (disabled || running) return;

    if (isDirectStudyCommand(input)) {
      launchStudyPane({ tab: "read" });
      return;
    }

    if (
      skillOpen &&
      paletteActions.length > 0 &&
      (slashActive || navigated || (!input.trim() && activeSkills.length === 0))
    ) {
      paletteActions[safeIndex]?.run();
      return;
    }
    if (!slashActive || !paletteActions.length) {
      if (skillOpen) togglePalette(false);
      if (contextOpen) closeContextPopover();
      send();
    }
  }

  const hasChips =
    attachments.length > 0 || contextAttachments.length > 0 || Boolean(authorizedFolder);

  return (
    <footer
      className="ia-chat-composer ia-chat-composer--minimal"
      data-voice-recording={voiceRecording ? "true" : undefined}
    >
      <div className="cp-composer-anchor" ref={composerAnchorRef}>
        <SkillLauncherPopover
          open={skillOpen}
          query={slashQuery}
          skills={visibleSkills}
          selectedSkillIds={activeSkillIdSet}
          matchingRoles={matchingRoles}
          activeIndex={safeIndex}
          onActiveIndexChange={setActiveIndex}
          onSelectSkill={mountSkill}
          onClearAllSkills={clearAllMountedSkills}
          onSelectRole={pickRole}
          onOpenStudyPane={onOpenStudyPane ? launchStudyPane : undefined}
          showStudySummon={effectiveRepoScan}
          onClose={closeSkillPopover}
          disabled={disabled || running}
          popoverRef={skillPopoverRef}
          anchorRef={composerAnchorRef}
          optionRefs={optionRefs}
        />

        <AddContextPopover
          open={contextOpen}
          selectedModel={selectedModel}
          hasAuthorizedFolder={Boolean(authorizedFolder)}
          authorizedFolderName={authorizedFolder?.folder_name ?? null}
          repoScanEnabled={effectiveRepoScan}
          caseExhibitEnabled={effectiveCaseExhibit}
          pptxRedactionEnabled={effectivePptxRedaction}
          liveDevices={liveDevices}
          attachedContextIds={attachedContextIdSet}
          onPickDocFiles={() =>
            effectiveRepoScan
              ? triggerFilePicker(".pdf,.docx,.pptx,.md,.txt,.zip")
              : triggerFilePicker(".pdf,.docx,.pptx,.md,.txt")
          }
          onPickFolder={triggerFolderPicker}
          onPickImageFiles={() => triggerFilePicker(".png,.jpg,.jpeg,.webp,.gif")}
          onClose={closeContextPopover}
          disabled={disabled || running || folderAuthorizing}
          popoverRef={addContextPopoverRef}
          anchorRef={composerAnchorRef}
          onAddContext={onAddContext ? mountProject : undefined}
          onRemoveContext={!mentionMode ? onRemoveContext : undefined}
        />

        {topSlot}

        <form
          data-tour-id="composer"
          className={`ia-chat-composer-box${mockMode?.active ? " is-mock-answer" : ""}${dragActive ? " is-drag-active" : ""}`}
          data-airy-empty={!mobile && showPaperSwallow ? "true" : undefined}
          data-idle-mobile={idleMobile || undefined}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
          onSubmit={(event) => {
            event.preventDefault();
            if (isDirectStudyCommand(input)) {
              launchStudyPane({ tab: "read" });
              return;
            }
            send();
          }}
        >
        {!mobile && showPaperSwallow ? <ComposerSwallowDoodle /> : null}
        {onAddFiles && (
          <input
            ref={(el) => {
              localFileInput.current = el;
              if (fileInputRef) fileInputRef.current = el;
            }}
            type="file"
            multiple
            accept=".png,.jpg,.jpeg,.webp,.gif,.pdf,.docx,.pptx,.md,.txt,.zip"
            className="cp-sr-only"
            data-testid="composer-file-input"
            aria-label={label("上传面经图片或文档", "Upload interview images or files")}
            disabled={disabled || running}
            onChange={(event) => {
              const picked = Array.from(event.target.files ?? []);
              if (picked.length > 0) onAddFiles(picked);
              event.target.value = "";
            }}
          />
        )}

        <input
          ref={localFolderInput}
          type="file"
          multiple
          // @ts-expect-error webkitdirectory is supported by Chromium/Safari/Firefox browsers
          webkitdirectory=""
          directory=""
          className="cp-sr-only"
          data-testid="composer-folder-input"
          aria-label={label("授权本地文件夹只读访问", "Authorize read-only local folder")}
          disabled={disabled || running || folderAuthorizing}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            if (!files.length) return;
            setFolderWarning("");
            void onAuthorizeFolder?.(files).catch((error) => setFolderWarning(normalizeError(error).message));
          }}
        />

        {activeExamFocus && !mockMode?.active && (
          <div className="ia-composer-exam-pill" data-testid="composer-exam-focus-pill" role="status">
            <span className="ia-composer-exam-pill-copy">
              <KitIcon name="target" size={13} />
              <strong>
                {activeExamFocus.orderNo
                  ? label(
                      `当前聚焦：第 ${activeExamFocus.orderNo} 题`,
                      `Focused: Question ${activeExamFocus.orderNo}`,
                    )
                  : label(
                      `当前绑定：整场复盘`,
                      `Bound: Full review`,
                    )}
              </strong>
              {activeExamFocus.questionTitle && (
                <span className="ia-composer-exam-pill-title">
                  {activeExamFocus.questionTitle}
                </span>
              )}
              {activeExamFocus.rubricCriterion && (
                <span className="ia-composer-exam-pill-rubric">
                  {label("评分项：", "Rubric: ")}
                  {activeExamFocus.rubricCriterion}
                </span>
              )}
            </span>
            {onReturnToExamReport && (
              <button
                type="button"
                className="cp-m-exam-focus-back"
                data-testid="composer-exam-return-report"
                onClick={onReturnToExamReport}
              >
                {activeExamFocus.orderNo
                  ? label("回原题", "Question")
                  : label("看报告", "Report")}
              </button>
            )}
            {onClearExamFocus && (
              <button
                type="button"
                className="ia-composer-exam-pill-clear"
                onClick={onClearExamFocus}
                aria-label={
                  activeExamFocus.orderNo
                    ? label("切回整场考试复盘", "Switch back to whole exam")
                    : label("解除考试聚焦", "Clear exam focus")
                }
              >
                ×
              </button>
            )}
          </div>
        )}

        {activeSkills.length > 0 && !mockMode?.active && (
          <div className="cp-composer-skill-strip" data-testid="composer-active-skill-strip">
            {activeSkills.map((sk) => (
              <span
                key={sk.id}
                className="cp-active-skill-pill"
                data-testid={
                  sk.id === activeSkill?.id
                    ? "composer-active-skill-pill"
                    : `composer-active-skill-pill-${sk.id}`
                }
              >
                <SkillIcon icon={sk.icon} size={13} />
                <strong>{label(sk.titleZh, sk.titleEn)}</strong>
                <button
                  type="button"
                  className="cp-active-skill-clear"
                  data-testid={
                    sk.id === activeSkill?.id
                      ? "composer-active-skill-clear"
                      : `composer-active-skill-clear-${sk.id}`
                  }
                  onClick={() => removeMountedSkill(sk.id)}
                  aria-label={label(`取消技能 ${sk.titleZh}`, `Clear skill ${sk.titleEn}`)}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              </span>
            ))}

            {activeSkills.some((sk) => sk.params.length > 0) && (() => {
              const paramKeyCounts: Record<string, number> = {};
              for (const sk of activeSkills) {
                for (const p of sk.params) {
                  paramKeyCounts[p.key] = (paramKeyCounts[p.key] ?? 0) + 1;
                }
              }
              return (
                <div className="cp-skill-params-row" data-testid="composer-skill-params">
                  {activeSkills.flatMap((sk) =>
                    sk.params.map((param) => {
                      const skParams = skillParamsById[sk.id] ?? {};
                      const val = skParams[param.key] ?? param.defaultValue;
                      const paramLabel =
                        activeSkills.length > 1
                          ? `${label(sk.titleZh, sk.titleEn).slice(0, 4)}·${label(param.labelZh, param.labelEn)}`
                          : label(param.labelZh, param.labelEn);
                      const paramTestId =
                        paramKeyCounts[param.key] > 1
                          ? `skill-param-${sk.id}-${param.key}`
                          : `skill-param-${param.key}`;
                      return (
                        <label key={`${sk.id}:${param.key}`} className="cp-skill-param-pill">
                          <span className="cp-skill-param-label">{paramLabel}:</span>
                          <select
                            className="cp-skill-param-select"
                            data-testid={paramTestId}
                            data-skill-param={`${sk.id}:${param.key}`}
                            aria-label={paramLabel}
                            value={val}
                            disabled={disabled || running}
                            onChange={(event) => changeSkillParam(sk.id, param.key, event.target.value)}
                          >
                            {param.options.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {label(opt.labelZh, opt.labelEn)}
                              </option>
                            ))}
                          </select>
                        </label>
                      );
                    }),
                  )}
                </div>
              );
            })()}

            {activeSkills.some((sk) => sk.id === "exam") && onToggleExam && (
              <button
                type="button"
                className="cp-skill-quick-action"
                data-testid="skill-open-exam-panel"
                disabled={disabled || running}
                onClick={onToggleExam}
              >
                {label("展开组卷表单", "Exam form")}
              </button>
            )}
          </div>
        )}

        {folderWarning && (
          <p className="cp-ctx-nl-hint" role="alert">
            {folderWarning}
          </p>
        )}

        {hasChips && (
          <div
            className="cp-composer-attachments cp-composer-context-chips"
            data-testid="composer-attachment-tray"
          >
            {authorizedFolder && (
              <span
                className="cp-composer-attach-chip cp-composer-folder is-pinned"
                data-testid="composer-authorized-folder-chip"
                title={sessionId
                  ? label(`已授权只读访问「${authorizedFolder.folder_name}」`, `Read-only access to ${authorizedFolder.folder_name}`)
                  : label(`「${authorizedFolder.folder_name}」将在发送时授权只读访问`, `Grant read-only access to ${authorizedFolder.folder_name} on send`)}
              >
                <FolderOpen size={12} aria-hidden="true" />
                <span className="cp-composer-attach-name">{authorizedFolder.folder_name}</span>
                <small className="cp-tabular">
                  {label(
                    `${authorizedFolder.file_count} 个文件 · ${sessionId ? "只读" : "待发送"}`,
                    `${authorizedFolder.file_count} files · ${sessionId ? "read-only" : "pending"}`,
                  )}
                </small>
                {onRevokeFolder && (
                  <button
                    type="button"
                    className="cp-composer-attach-rm"
                    disabled={folderAuthorizing}
                    data-testid="composer-revoke-folder-btn"
                    aria-label={label(
                      `撤销文件夹 ${authorizedFolder.folder_name} 访问权限`,
                      `Revoke folder access for ${authorizedFolder.folder_name}`,
                    )}
                    onClick={() => void onRevokeFolder()}
                  >
                    ×
                  </button>
                )}
              </span>
            )}
            {attachments.map((file, idx) => {
              const isImg = isImageFile(file);
              const kb = Math.max(1, Math.round(file.size / 1024));
              const fileKey = `${file.name}:${file.size}:${idx}`;
              return (
                <span key={fileKey} className="cp-composer-attach-chip">
                  {isImg ? <ImageIcon size={12} aria-hidden="true" /> : <FileText size={12} aria-hidden="true" />}
                  <span className="cp-composer-attach-name" title={file.name}>
                    {file.name}
                  </span>
                  <small className="cp-tabular">{kb}KB</small>
                  {onRemoveFile && (
                    <button
                      type="button"
                      className="cp-composer-attach-rm"
                      aria-label={label(`移除 ${file.name}`, `Remove ${file.name}`)}
                      onClick={() => onRemoveFile(idx)}
                    >
                      ×
                    </button>
                  )}
                </span>
              );
            })}

            {contextAttachments.map((chip) => {
              const isPinned = Boolean(chip.pinned);
              return (
                <span
                  key={chip.id}
                  className={`cp-composer-attach-chip cp-context-chip${isPinned ? " is-pinned" : ""}${chip.kind === "local_folder" ? " is-local-folder" : ""}`}
                  data-testid={`composer-context-chip-${chip.id}`}
                >
                  {renderContextIcon(chip.kind)}
                  <span className="cp-composer-attach-name" title={chip.subtitle || chip.label}>
                    {chip.label}
                  </span>
                  {isPinned && (
                    <small className="cp-chip-pin-tag">{label("常驻", "Pinned")}</small>
                  )}
                  {onTogglePinContext && (
                    <button
                      type="button"
                      className={`cp-chip-pin-btn${isPinned ? " is-pinned" : ""}`}
                      data-testid={`context-pin-${chip.id}`}
                      aria-pressed={isPinned}
                      aria-label={
                        isPinned
                          ? label(`取消固定 ${chip.label}`, `Unpin ${chip.label}`)
                          : label(`固定 ${chip.label} 为会话常驻`, `Pin ${chip.label} to session`)
                      }
                      title={
                        isPinned
                          ? label("已固定为会话常驻 · 点击取消", "Pinned to session · click to unpin")
                          : label("仅本条消息消费 · 固定常驻", "Turn-scoped · Pin")
                      }
                      onClick={() => onTogglePinContext(chip.id)}
                    >
                      <Pin size={11} aria-hidden="true" />
                    </button>
                  )}
                  {onRemoveContext && (
                    <button
                      type="button"
                      className="cp-composer-attach-rm"
                      data-testid={`context-rm-${chip.id}`}
                      aria-label={label(`移除 ${chip.label}`, `Remove ${chip.label}`)}
                      onClick={() => onRemoveContext(chip.id)}
                    >
                      ×
                    </button>
                  )}
                </span>
              );
            })}
          </div>
        )}

        {mockMode?.active ? (
          <div className="ia-composer-mock-strip" role="status">
            <span className="ia-composer-mock-title">
              <KitIcon name="target" size={14} />
              <strong>
                {label(
                  `模拟面试作答 · 第 ${mockMode.stageIndex + 1}/${mockMode.totalStages} 步 · ${mockMode.stageName}`,
                  `Mock interview answer · Step ${mockMode.stageIndex + 1}/${mockMode.totalStages} · ${mockMode.stageName}`,
                )}
              </strong>
            </span>
            <small className="ia-composer-mock-draft">
              {mockMode.draftSaved
                ? label("草稿已自动保存", "Draft autosaved")
                : label("草稿保存在本机", "Draft saved locally")}
            </small>
          </div>
        ) : selected ? (
          <div className="ia-composer-topbar">
            <div className="ia-chat-selected">
              <span>{t("interview.role." + selected.id)}</span>
              <button
                type="button"
                onClick={() => selectRole(null)}
                aria-label={t("interview.role.reset")}
              >
                ×
              </button>
            </div>
          </div>
        ) : null}

        <textarea
          ref={(el) => {
            localTextarea.current = el;
            if (textareaRef) textareaRef.current = el;
          }}
          className="ia-composer-input"
          rows={1}
          aria-label={t("interview.composer.input")}
          disabled={disabled}
          value={input}
          maxLength={8000}
          onKeyDown={inputKey}
          onPaste={handlePaste}
          onCompositionStart={() => { composingRef.current = true; }}
          onCompositionEnd={(event) => {
            composingRef.current = false;
            updateMention(event.currentTarget.value, event.currentTarget.selectionStart);
          }}
          onChange={(event) => {
            setSlashDismissed(false);
            put(event.target.value);
            updateMention(event.target.value, event.target.selectionStart);
          }}
          placeholder={
            placeholderOverride ||
            (mobile
              ? mockMode?.active
                ? label("草稿保存在本机，提交后原答会存入对话。", "Drafts are saved locally; submitted answers are stored in the conversation.")
                : activeSkills.length
                  ? label("补充要求，或直接发送…", "Add details or tap send…")
                  : effectiveRepoScan
                    ? label("输入问题、粘贴 JD，或点右侧语音…", "Ask a question, paste a JD, or tap mic…")
                    : label("输入案例、粘贴 JD，或点右侧语音…", "Share a case, paste a JD, or tap mic…")
              : undefined) ||
            (mockMode?.active
              ? label(
                  "草稿保存在本机，提交后原答会存入对话。",
                  "Drafts are saved locally; submitted answers are stored in the conversation.",
                )
              : activeSkills.length > 0
                ? effectiveRepoScan
                  ? label(
                      `已挂载 ${activeSkills.map((s) => s.command).join(" + ")}：直接按 Enter 启动，或补充项目名/链接/具体要求…`,
                      `${activeSkills.map((s) => s.command).join(" + ")} ready: press Enter to launch, or add specifics…`,
                    )
                  : label(
                      `已挂载 ${activeSkills.map((s) => s.command).join(" + ")}：直接按 Enter 启动，或补充案例背景与要求…`,
                      `${activeSkills.map((s) => s.command).join(" + ")} ready: press Enter to launch, or add case details…`,
                    )
                : effectiveRepoScan
                  ? label(
                      "输入项目细节、粘贴目标 JD，或直接开口讲思路…",
                      "Share project details, paste a target JD, or tap to speak…",
                    )
                  : label(
                      "输入 Case 题目、粘贴商业背景或目标 JD，开始结构化演练…",
                      "Share a case prompt, business brief, or target JD to start structuring…",
                    ))
          }
        />

        {mobile && status && <span role="status">{status}</span>}
        <div className="ia-chat-actions ia-chat-composer-actions ia-composer-minimal-bar">
          <div className="ia-composer-minimal-left" data-tour-id="composer-pills">
            <button
              ref={plusTriggerRef}
              type="button"
              className={`ia-composer-toolbar-pill${contextOpen ? " is-active" : ""}`}
              data-testid="composer-plus-trigger"
              aria-expanded={contextOpen}
              aria-label={
                effectiveRepoScan
                  ? label("添加本地文件、文件夹授权或图片", "Add local files, folder access, or images")
                  : label("添加案例文稿、简历或图表截图", "Add case decks, resume, or chart images")
              }
              title={
                effectiveRepoScan
                  ? label("添加本地文件 / 授权文件夹 / 图片", "Add local files, folder, or images")
                  : label("添加案例文稿 / 简历 / 图表截图", "Add case decks, resume, or chart images")
              }
              disabled={disabled || running}
              onClick={() => {
                mentionRange.current = null;
                setMentionMode(false);
                const next = !contextOpen;
                if (next) {
                  togglePalette(false);
                  setSlashDismissed(true);
                }
                setAddContextOpen(next);
              }}
            >
              <KitIcon name="plus" size={14} />
              <span className="ia-composer-toolbar-label">
                {effectiveRepoScan
                  ? label("挂载资料", "Attach")
                  : label("挂载案例或简历", "Attach Case or Resume")}
              </span>
            </button>

            <button
              ref={skillsTriggerRef}
              type="button"
              className={`ia-composer-toolbar-pill${skillOpen || activeSkills.length > 0 ? " is-active" : ""}`}
              data-testid="composer-skills-trigger"
              aria-expanded={skillOpen}
              aria-label={label("打开面试技能（支持多选）", "Open interview skills (multi-select)")}
              title={label("面试与备战技能（支持多选，也可输入 /）", "Interview & prep skills (multi-select, or type /)")}
              disabled={disabled || running}
              onClick={() => {
                const next = !skillOpen;
                if (skillOpen && slash) put("");
                if (next) {
                  setAddContextOpen(false);
                  setSlashDismissed(false);
                } else {
                  setSlashDismissed(true);
                }
                togglePalette(next);
                if (next && !mobile) focusTextarea();
              }}
            >
              <code className="ia-composer-slash-glyph" aria-hidden="true">/</code>
              <span className="ia-composer-toolbar-label">
                {activeSkills.length > 0
                  ? label(`技能 (${activeSkills.length})`, `Skills (${activeSkills.length})`)
                  : label("技能", "Skills")}
              </span>
            </button>

            {onChangeThinkingMode && (
              <button
                type="button"
                className={`ia-composer-toolbar-pill ia-composer-thinking-pill${thinkingMode === "enabled" ? " is-active" : ""}`}
                data-testid="composer-thinking-toggle"
                data-thinking-mode={thinkingMode}
                aria-pressed={thinkingMode === "enabled"}
                disabled={disabled || running}
                aria-label={
                  thinkingMode === "enabled"
                    ? label("深度思考已开启，点击切换为快速直答", "Deep thinking is on; click for fast reply")
                    : label("快速直答已开启，点击切换为深度思考", "Fast reply is on; click for deep thinking")
                }
                title={
                  thinkingMode === "enabled"
                    ? label("深度思考已开启 · 实时展示推理与工具调用过程", "Deep thinking ON · streams reasoning & tool timeline")
                    : label("快速直答 · 跳过长推理链，适合简短追问", "Fast reply · skips long reasoning for quick follow-ups")
                }
                onClick={() =>
                  onChangeThinkingMode(thinkingMode === "enabled" ? "disabled" : "enabled")
                }
              >
                {thinkingMode === "enabled" ? (
                  <Brain size={14} aria-hidden="true" />
                ) : (
                  <Zap size={13} aria-hidden="true" />
                )}
                <span className="ia-composer-toolbar-label">
                  {thinkingMode === "enabled"
                    ? label("深度思考", "Deep Think")
                    : label("快速直答", "Fast Reply")}
                </span>
              </button>
            )}

            {!mobile && status && <span role="status">{status}</span>}
          </div>

          <div className="ia-composer-minimal-right">
            <ModelPickerButton
              sessionId={sessionId}
              sessionModelId={sessionModelId}
              selectedModel={selectedModel}
              onSelectModel={handleModelSelect}
              hasImageAttachment={hasImageAttachment}
              disabled={disabled || running}
              onWillOpen={() => {
                togglePalette(false);
                setAddContextOpen(false);
              }}
            />

            <HoldToTalkButton
              english={english}
              disabled={disabled || running}
              variant="compact"
              enableHotkey
              testId="composer-voice-btn"
              onRecordingChange={setVoiceRecording}
              onTranscript={(spoken) => {
                const el = localTextarea.current;
                const current = input;
                if (
                  el &&
                  typeof el.selectionStart === "number" &&
                  typeof el.selectionEnd === "number"
                ) {
                  const startPos = el.selectionStart;
                  const endPos = el.selectionEnd;
                  const before = current.slice(0, startPos);
                  const after = current.slice(endPos);
                  const padLeft = before && !/\s$/.test(before) ? " " : "";
                  const next = (before + padLeft + spoken + after).slice(0, 8000);
                  put(next);
                  requestAnimationFrame(() => {
                    const pos = Math.min(next.length, before.length + padLeft.length + spoken.length);
                    el.focus?.();
                    el.setSelectionRange?.(pos, pos);
                  });
                } else {
                  const sep = current && !/\s$/.test(current) ? " " : "";
                  put((current + sep + spoken).slice(0, 8000));
                }
              }}
            />

            {running ? (
              <button
                type="button"
                className="ia-chat-primary ia-chat-send ia-chat-send-label"
                onClick={interrupt}
                disabled={disabled}
              >
                {t("interview.stop")}
              </button>
            ) : mockMode?.active ? (
              <button
                className="ia-chat-primary ia-chat-send ia-chat-send-label"
                type="submit"
                disabled={!input.trim() || disabled}
              >
                <span>{mockMode.submitLabel}</span>
                <KitIcon name="send" size={14} />
              </button>
            ) : onOpenVoiceCompanion && !hasSendableContent ? (
              <button
                type="button"
                className="ia-chat-voice-companion-cta"
                data-testid="composer-voice-companion-btn"
                disabled={disabled}
                aria-label={label("开启语音伴学", "Start voice companion")}
                title={label("开启语音伴学", "Start voice companion")}
                onClick={onOpenVoiceCompanion}
              >
                <KitIcon name="audio" size={15} />
                <span>{label("语音伴学", "Voice")}</span>
              </button>
            ) : (
              <button
                className="ia-chat-primary ia-chat-send"
                type="submit"
                aria-label={t("interview.send")}
                aria-busy={submitting || undefined}
                disabled={!hasSendableContent || disabled}
              >
                {submitting ? (
                  <span className="cp-send-spinner" aria-hidden="true" />
                ) : (
                  <KitIcon name="arrow-up" size={16} />
                )}
              </button>
            )}
          </div>
        </div>
      </form>
      </div>
    </footer>
  );
}
