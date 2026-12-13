import React, { lazy, Suspense, useEffect, useState } from 'react';
import { Route, Routes, useInRouterContext, useLocation } from 'react-router-dom';
import { localWorkspace, switchLocalWorkspace } from './api/localTransport';
import { AppStateProvider } from './components/AppState';
import ImportMonitor from './components/ImportMonitor';
import WorkspaceLogin, { useWorkspaceSession } from './components/WorkspaceLogin';
import { WorkspacePodcastPlayer } from './podcasts/PodcastPlayer';
import DocsCenterPage from './public/DocsCenterPage';
import PublicLandingPage from './public/PublicLandingPage';
import { isZeroCostPublicRoute } from './public/editorialTheme';

const InterviewWorkspace = lazy(() => import('./interview/InterviewWorkspace'));

function SessionScopedWorkspace() {
  const { sessionNamespaceKey, activeWorkspace } = useWorkspaceSession();
  const scopeKey = `${sessionNamespaceKey}:${activeWorkspace}`;
  return (
    <React.Fragment key={scopeKey}>
      <AppStateProvider>
        <WorkspacePodcastPlayer key={scopeKey}>
          <Suspense fallback={<p role="status">正在打开工作区…</p>}>
            <InterviewWorkspace />
          </Suspense>
          <ImportMonitor reviewPath="/library/notes?review=1" />
        </WorkspacePodcastPlayer>
      </AppStateProvider>
    </React.Fragment>
  );
}

function AuthenticatedWorkspaceApp() {
  return (
    <WorkspaceLogin hideTopSignOut>
      <SessionScopedWorkspace />
    </WorkspaceLogin>
  );
}

function RoutedAppSwitch() {
  const location = useLocation();
  const [, setSessionTick] = useState(0);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const bump = () => setSessionTick((n) => n + 1);
    window.addEventListener('cp-session-changed', bump);
    return () => window.removeEventListener('cp-session-changed', bump);
  }, []);

  const params = new URLSearchParams(location.search);
  const wantsDemo = params.get('demo') === '1';
  if (wantsDemo && localWorkspace() !== 'demo') {
    try {
      switchLocalWorkspace('demo', { silent: true });
    } catch {
      /* ignore storage errors */
    }
  }

  if (location.pathname === '/docs' || location.pathname.startsWith('/docs/')) {
    return (
      <Routes>
        <Route path="/docs" element={<DocsCenterPage />} />
        <Route path="/docs/:slug" element={<DocsCenterPage />} />
        <Route path="/docs/*" element={<DocsCenterPage />} />
      </Routes>
    );
  }

  if (location.pathname === '/welcome') {
    return <PublicLandingPage />;
  }

  if (location.pathname === '/' && isZeroCostPublicRoute(location.pathname, location.search)) {
    return <PublicLandingPage />;
  }

  return <AuthenticatedWorkspaceApp />;
}

export default function App() {
  const inRouter = useInRouterContext();
  if (!inRouter) {
    return <AuthenticatedWorkspaceApp />;
  }
  return <RoutedAppSwitch />;
}
