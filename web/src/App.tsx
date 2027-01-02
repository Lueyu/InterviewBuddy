import React, { lazy, Suspense, useEffect, useState } from 'react';
import { Route, Routes, useInRouterContext, useLocation } from 'react-router-dom';
import { AppStateProvider } from './components/AppState';
import ImportMonitor from './components/ImportMonitor';
import WorkspaceLogin, { useWorkspaceSession } from './components/WorkspaceLogin';
import { WorkspacePodcastPlayer } from './podcasts/PodcastPlayer';
import DocsCenterPage from './public/DocsCenterPage';
import PublicLandingPage from './public/PublicLandingPage';
import BanksHubPage from './public/banks/BanksHubPage';
import { isZeroCostPublicRoute } from './public/editorialTheme';
import { AppQueryProvider } from './query/client';

const InterviewWorkspace = lazy(() => import('./interview/InterviewWorkspace'));

function SessionScopedWorkspace() {
  const { sessionNamespaceKey, activeWorkspace } = useWorkspaceSession();
  const scopeKey = `${sessionNamespaceKey}:${activeWorkspace}`;
  return (
    <React.Fragment key={scopeKey}>
      <AppQueryProvider scopeKey={scopeKey}>
        <AppStateProvider>
          <WorkspacePodcastPlayer key={scopeKey}>
            <Suspense
              fallback={
                <div className="cp-boot-skeleton" role="status" aria-busy="true" aria-label="正在打开工作台…">
                  <div className="cp-boot-skeleton-rail" aria-hidden="true" />
                  <div className="cp-boot-skeleton-main" aria-hidden="true">
                    <div className="cp-boot-skeleton-bar" />
                    <div className="cp-boot-skeleton-card" />
                    <div className="cp-boot-skeleton-card" />
                  </div>
                </div>
              }
            >
              <InterviewWorkspace />
            </Suspense>
            <ImportMonitor reviewPath="/library/notes?review=1" />
          </WorkspacePodcastPlayer>
        </AppStateProvider>
      </AppQueryProvider>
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

  if (location.pathname === '/docs' || location.pathname.startsWith('/docs/')) {
    return (
      <Routes>
        <Route path="/docs" element={<DocsCenterPage />} />
        <Route path="/docs/:slug" element={<DocsCenterPage />} />
        <Route path="/docs/*" element={<DocsCenterPage />} />
      </Routes>
    );
  }

  if (location.pathname === '/banks' || location.pathname.startsWith('/banks/')) {
    return (
      <Routes>
        <Route path="/banks" element={<BanksHubPage />} />
        <Route path="/banks/*" element={<BanksHubPage />} />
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
