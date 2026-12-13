import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { authApi, type OnboardingStatePayload } from '../../api/auth';
import { getWorkspace } from '../../api/client';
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
  dismissChecklist: () => Promise<void>;
  replayWizard: () => Promise<void>;
  replayTour: () => Promise<void>;
  markCompetencyVisited: () => Promise<void>;
}

const OnboardingContext = createContext<OnboardingContextValue>({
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
  const [state, setState] = useState<OnboardingStatePayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [tourOpen, setTourOpen] = useState(false);
  const isDemoWorkspace = Boolean(state?.workspace?.is_demo || workspace === 'demo');

  const refresh = useCallback(async () => {
    try {
      const data = await authApi.onboardingState();
      setState(data);
    } catch {
      /* gracefully degrade if endpoint unreachable in unit tests */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    void refresh();
  }, [workspace, refresh]);

  useEffect(() => {
    const onChanged = () => {
      void refresh();
    };
    window.addEventListener('interview-context-changed', onChanged);
    window.addEventListener('study-history-changed', onChanged);
    return () => {
      window.removeEventListener('interview-context-changed', onChanged);
      window.removeEventListener('study-history-changed', onChanged);
    };
  }, [refresh]);

  // Auto-route to /onboarding when newly registered wizard hasn't been completed/skipped
  useEffect(() => {
    if (loading || !state) return;
    const isOnboarding = location.pathname === '/onboarding';
    const isExamFocus = location.pathname.startsWith('/chat/exam/');
    if (state.onboarding.should_show_wizard && !isOnboarding && !isExamFocus) {
      navigate('/onboarding', { replace: true });
      return;
    }
    const isChatHome = location.pathname === '/chat' || location.pathname === '/';
    if (!state.onboarding.should_show_wizard && state.onboarding.should_show_tour && isChatHome) {
      setTourOpen(true);
    } else if (!state.onboarding.should_show_tour) {
      setTourOpen(false);
    }
  }, [loading, state, location.pathname, navigate]);

  const saveProfile = useCallback(
    async (payload: SaveProfilePayload) => {
      const next = await authApi.patchOnboarding({ action: 'save_profile', ...payload });
      setState(next);
      window.dispatchEvent(new Event('interview-context-changed'));
    },
    [],
  );

  const markExperienceImported = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'mark_experience_imported' });
    setState(next);
  }, []);

  const initDevicePair = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'init_device_pair' });
    setState(next);
  }, []);

  const skipDevicePair = useCallback(async () => {
    const next = await authApi.patchOnboarding({ action: 'skip_device_pair' });
    setState(next);
  }, []);

  const completeWizard = useCallback(
    async (destination = '/chat') => {
      if (isDemoWorkspace) {
        setTourOpen(false);
        navigate(destination, { replace: true });
        return;
      }
      const next = await authApi.patchOnboarding({ action: 'complete_wizard' });
      setState(next);
      setTourOpen(Boolean(next.onboarding.should_show_tour));
      navigate(destination, { replace: true });
    },
    [isDemoWorkspace, navigate],
  );

  const skipWizard = useCallback(async () => {
    if (isDemoWorkspace) {
      setTourOpen(false);
      navigate('/chat', { replace: true });
      return;
    }
    const next = await authApi.patchOnboarding({ action: 'skip_wizard' });
    setState(next);
    setTourOpen(false);
    navigate('/chat', { replace: true });
  }, [isDemoWorkspace, navigate]);

  const completeTour = useCallback(async () => {
    setTourOpen(false);
    if (isDemoWorkspace) return;
    const next = await authApi.patchOnboarding({ action: 'complete_tour' });
    setState(next);
  }, [isDemoWorkspace]);

  const skipTour = useCallback(async () => {
    setTourOpen(false);
    if (isDemoWorkspace) return;
    const next = await authApi.patchOnboarding({ action: 'skip_tour' });
    setState(next);
  }, [isDemoWorkspace]);

  const dismissChecklist = useCallback(async () => {
    if (isDemoWorkspace) return;
    const next = await authApi.patchOnboarding({ action: 'dismiss_checklist' });
    setState(next);
  }, [isDemoWorkspace]);

  const replayWizard = useCallback(async () => {
    setTourOpen(false);
    if (isDemoWorkspace) return;
    const next = await authApi.patchOnboarding({ action: 'replay_wizard' });
    setState(next);
    navigate('/onboarding');
  }, [isDemoWorkspace, navigate]);

  const replayTour = useCallback(async () => {
    if (isDemoWorkspace) {
      navigate('/chat');
      setTourOpen(true);
      return;
    }
    const next = await authApi.patchOnboarding({ action: 'replay_tour' });
    setState(next);
    navigate('/chat');
    setTourOpen(true);
  }, [isDemoWorkspace, navigate]);

  const markCompetencyVisited = useCallback(async () => {
    if (isDemoWorkspace || !state || state.checklist.material_or_competency_checked) return;
    try {
      const next = await authApi.patchOnboarding({ action: 'mark_competency_visited' });
      setState(next);
    } catch {
      /* ignore */
    }
  }, [isDemoWorkspace, state]);

  const value = useMemo<OnboardingContextValue>(
    () => ({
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
      dismissChecklist,
      replayWizard,
      replayTour,
      markCompetencyVisited,
    ],
  );

  return <OnboardingContext.Provider value={value}>{children}</OnboardingContext.Provider>;
}
