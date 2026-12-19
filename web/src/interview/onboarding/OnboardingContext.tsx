import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { authApi, type OnboardingStatePayload } from '../../api/auth';
import { getWorkspace } from '../../api/client';
import { useAppQuery, useOptionalQueryClient } from '../../query/client';
import { onboardingStateQuery, queryKeys } from '../../query/keys';
import './onboarding.css';

export interface SaveProfilePayload {
  pack_id?: string;
  industry_key?: string;
  target_role: string;
  target_level: string;
  custom_level_label?: string | null;
  jd_excerpt?: string | null;
  focus_domains: string[];
}

interface OnboardingContextValue {
  provided?: boolean;
  state: OnboardingStatePayload | null;
  loading: boolean;
  tourOpen: boolean;
  refresh: () => Promise<void>;
  saveProfile: (payload: SaveProfilePayload) => Promise<void>;
  markExperienceImported: () => Promise<void>;
  initDevicePair: () => Promise<void>;
  skipDevicePair: () => Promise<void>;
  completeWizard: (destination?: string) => Promise<void>;
  skipWizard: () => Promise<void>;
  completeTour: () => Promise<void>;
  skipTour: () => Promise<void>;
  closeTourForVisit: () => void;
  dismissChecklist: () => Promise<void>;
  replayWizard: () => Promise<void>;
  replayTour: () => Promise<void>;
  markCompetencyVisited: () => Promise<void>;
}

const OnboardingContext = createContext<OnboardingContextValue>({
  provided: false,
  state: null,
  loading: false,
  tourOpen: false,
  refresh: async () => {},
  saveProfile: async () => {},
  markExperienceImported: async () => {},
  initDevicePair: async () => {},
  skipDevicePair: async () => {},
  completeWizard: async () => {},
  skipWizard: async () => {},
  completeTour: async () => {},
  skipTour: async () => {},
  closeTourForVisit: () => {},
  dismissChecklist: async () => {},
  replayWizard: async () => {},
  replayTour: async () => {},
  markCompetencyVisited: async () => {},
});

export function useOnboarding(): OnboardingContextValue {
  return useContext(OnboardingContext);
}

export function OnboardingProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const workspace = getWorkspace();
  const queryClient = useOptionalQueryClient();
  const [overrideState, setOverrideState] = useState<OnboardingStatePayload | null>(null);
  const [tourOpen, setTourOpen] = useState(false);
  const dismissedTour = useRef(false);

  const onboardingQuery = useAppQuery(onboardingStateQuery());
  const { refetch: refetchOnboarding } = onboardingQuery;
  const state = overrideState ?? onboardingQuery.data ?? null;
  const loading = !state && onboardingQuery.isPending;

  const applyState = useCallback(
    (next: OnboardingStatePayload) => {
      if (queryClient) {
        // A new account can skip the wizard while its first GET is still in flight.
        const queryKey = queryKeys.onboardingState();
        void queryClient.cancelQueries({ queryKey, exact: true });
        queryClient.setQueryData(queryKey, next);
        setOverrideState(null);
      } else {
        setOverrideState(next);
      }
    },
    [queryClient],
  );

  const refresh = useCallback(async () => {
    try {
      const res = await refetchOnboarding();
      if (res.data) {
        setOverrideState(null);
      }
    } catch {
      /* gracefully degrade if endpoint unreachable in unit tests */
    }
  }, [refetchOnboarding]);

  const prevWorkspaceRef = useRef(workspace);
  useEffect(() => {
    if (prevWorkspaceRef.current === workspace) return;
    prevWorkspaceRef.current = workspace;
    dismissedTour.current = false;
    setTourOpen(false);
    setOverrideState(null);
    if (!queryClient) {
      void refetchOnboarding();
    }
  }, [workspace, queryClient, refetchOnboarding]);

  useEffect(() => {
    if (queryClient) return;
    const onChanged = () => {
      void refresh();
    };
    window.addEventListener('interview-context-changed', onChanged);
    window.addEventListener('study-history-changed', onChanged);
    return () => {
      window.removeEventListener('interview-context-changed', onChanged);
      window.removeEventListener('study-history-changed', onChanged);
    };
  }, [queryClient, refresh]);

  // Auto-route to /onboarding when newly registered wizard hasn't been completed/skipped
  useEffect(() => {
    if (loading || !state) return;
    const isOnboarding = location.pathname === '/onboarding';
    const isExamFocus = location.pathname.startsWith('/exam/');
    if (state.onboarding.should_show_wizard && !isOnboarding && !isExamFocus) {
      navigate('/onboarding', { replace: true });
      return;
    }
    const isChatHome = location.pathname === '/chat' || location.pathname === '/';
    setTourOpen(Boolean(isChatHome && !dismissedTour.current &&
      !state.onboarding.should_show_wizard && state.onboarding.should_show_tour));
  }, [loading, state, location.pathname, navigate]);

  const saveProfile = useCallback(
    async (payload: SaveProfilePayload) => {
      const next = await authApi.patchOnboarding({ action: 'save_profile', ...payload });
      applyState(next);
      window.dispatchEvent(new Event('interview-context-changed'));
    },
    [applyState],
  );

  const markExperienceImported = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'mark_experience_imported' });
    applyState(next);
  }, [applyState]);

  const initDevicePair = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'init_device_pair' });
    applyState(next);
  }, [applyState]);

  const skipDevicePair = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'skip_device_pair' });
    applyState(next);
  }, [applyState]);

  const completeWizard = useCallback(
    async (destination = '/chat') => {
      const next = await authApi.patchOnboarding({ action: 'complete_wizard' });
      applyState(next);
      dismissedTour.current = false;
      navigate(destination, { replace: true });
    },
    [applyState, navigate],
  );

  const skipWizard = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'skip_wizard' });
    applyState(next);
    setTourOpen(false);
    navigate('/chat', { replace: true });
  }, [applyState, navigate]);

  const closeTourForVisit = useCallback(() => {
    dismissedTour.current = true;
    setTourOpen(false);
  }, []);

  const completeTour = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'complete_tour' });
    applyState(next);
    closeTourForVisit();
  }, [applyState, closeTourForVisit]);

  const skipTour = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'skip_tour' });
    applyState(next);
    closeTourForVisit();
  }, [applyState, closeTourForVisit]);

  const dismissChecklist = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'dismiss_checklist' });
    applyState(next);
  }, [applyState]);

  const replayWizard = useCallback(async () => {
    setTourOpen(false);
    const next = await authApi.patchOnboarding({ action: 'replay_wizard' });
    applyState(next);
    navigate('/onboarding');
  }, [applyState, navigate]);

  const replayTour = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'replay_tour' });
    dismissedTour.current = false;
    applyState(next);
    navigate('/chat');
    setTourOpen(true);
  }, [applyState, navigate]);

  const markCompetencyVisited = useCallback(async () => {
    if (!state || state.checklist.material_or_competency_checked) return;
    try {
      const next = await authApi.patchOnboarding({ action: 'mark_competency_visited' });
      applyState(next);
    } catch {
      /* ignore */
    }
  }, [applyState, state]);

  const value = useMemo<OnboardingContextValue>(
    () => ({
      provided: true,
      state,
      loading,
      tourOpen,
      refresh,
      saveProfile,
      markExperienceImported,
      initDevicePair,
      skipDevicePair,
      completeWizard,
      skipWizard,
      completeTour,
      skipTour,
      closeTourForVisit,
      dismissChecklist,
      replayWizard,
      replayTour,
      markCompetencyVisited,
    }),
    [
      state,
      loading,
      tourOpen,
      refresh,
      saveProfile,
      markExperienceImported,
      initDevicePair,
      skipDevicePair,
      completeWizard,
      skipWizard,
      completeTour,
      skipTour,
      closeTourForVisit,
      dismissChecklist,
      replayWizard,
      replayTour,
      markCompetencyVisited,
    ],
  );

  return <OnboardingContext.Provider value={value}>{children}</OnboardingContext.Provider>;
}
