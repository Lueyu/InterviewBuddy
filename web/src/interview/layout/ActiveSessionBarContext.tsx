import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

export type SessionNoteUiStatus = "idle" | "running" | "synced" | "needs_update" | "failed";

export interface ActiveSessionNoteState {
  status: SessionNoteUiStatus;
  label: string;
  mobileLabel: string;
  newTurnCount: number;
  canOrganize: boolean;
  busy: boolean;
  noteId: number | null;
  noteTitle: string | null;
  viewNoteUrl: string;
  error: string;
  conflict: boolean;
  onPrimaryAction: () => void;
  onForceFull: () => void;
}

export interface ActiveSessionBarState {
  sessionId: number;
  title: string;
  turnCount: number;
  studyOpen: boolean;
  note: ActiveSessionNoteState;
  onStudy?: () => void;
  onVoiceCompanion: () => void;
  onIntake: () => void;
  onPodcast: () => void;
  onDeleteSession?: () => void;
}

function sessionBarSignature(state: ActiveSessionBarState | null): string {
  if (!state) return "null";
  const n = state.note;
  return JSON.stringify([
    state.sessionId,
    state.title,
    state.turnCount,
    state.studyOpen,
    n.status,
    n.label,
    n.mobileLabel,
    n.newTurnCount,
    n.canOrganize,
    n.busy,
    n.noteId,
    n.noteTitle,
    n.viewNoteUrl,
    n.error,
    n.conflict,
    Boolean(state.onStudy),
    Boolean(state.onDeleteSession),
  ]);
}

interface ActiveSessionBarContextValue {
  activeSession: ActiveSessionBarState | null;
  setActiveSession: (next: ActiveSessionBarState | null) => void;
}

const ActiveSessionBarContext = createContext<ActiveSessionBarContextValue | null>(null);

export function ActiveSessionBarProvider({ children }: { children: ReactNode }) {
  const [activeSession, setActiveSession] = useState<ActiveSessionBarState | null>(null);
  const value = useMemo(() => ({ activeSession, setActiveSession }), [activeSession]);
  return (
    <ActiveSessionBarContext.Provider value={value}>
      {children}
    </ActiveSessionBarContext.Provider>
  );
}

export function useActiveSessionBar(): ActiveSessionBarState | null {
  return useContext(ActiveSessionBarContext)?.activeSession ?? null;
}

export function usePublishActiveSessionBar(state: ActiveSessionBarState | null): void {
  const ctx = useContext(ActiveSessionBarContext);
  const setActiveSession = ctx?.setActiveSession;
  const latestRef = useRef<ActiveSessionBarState | null>(state);
  latestRef.current = state;
  const sig = sessionBarSignature(state);

  useEffect(() => {
    if (!setActiveSession) return;
    if (sig === "null" || !latestRef.current) {
      setActiveSession(null);
      return;
    }
    const snap = latestRef.current;
    // Wrap callbacks through latestRef so shell consumers always invoke fresh handlers without re-triggering renders.
    setActiveSession({
      ...snap,
      note: {
        ...snap.note,
        onPrimaryAction: () => latestRef.current?.note.onPrimaryAction(),
        onForceFull: () => latestRef.current?.note.onForceFull(),
      },
      onStudy: snap.onStudy ? () => latestRef.current?.onStudy?.() : undefined,
      onVoiceCompanion: () => latestRef.current?.onVoiceCompanion(),
      onIntake: () => latestRef.current?.onIntake(),
      onPodcast: () => latestRef.current?.onPodcast(),
      onDeleteSession: snap.onDeleteSession
        ? () => latestRef.current?.onDeleteSession?.()
        : undefined,
    });
  }, [setActiveSession, sig]);

  useEffect(() => {
    if (!setActiveSession) return;
    return () => setActiveSession(null);
  }, [setActiveSession]);
}
