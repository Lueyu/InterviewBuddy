import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { getWorkspace } from "../api/client";
import { useLocale } from "../i18n";
import ChatWorkspace from "./chat/ChatWorkspace";
import BedsideVoicePage from "./voice/BedsideVoicePage";
import { OwnerOnlyRoute } from "./dev/OwnerOnlyRoute";
import ExamWorkspace, { ExamConfiguration } from "./exam/ExamWorkspace";
import InterviewSettings from "./InterviewSettings";
import InterviewShell from "./InterviewShell";
import { InterviewAppearance } from "./appearance";
import { ErrorBoundary, SkeletonCard } from "./kit";
import { OnboardingProvider } from "./onboarding/OnboardingContext";
import { OnboardingWizard } from "./onboarding/OnboardingWizard";
import SpotlightTour from "./onboarding/SpotlightTour";
import {
  loadDevTelemetryChunk,
  loadLibraryChunk,
  loadPluginsChunk,
  loadTwinProfileChunk,
} from "../query/prefetch";
import "./interview.css";
import "./styles/tokens-v4.css";
import "./kit/kit.css";
import "./styles/editorial-v5.css";
import "./mobile/mobile-native.css";
import "./mobile/mobile-controls.css";

const Library = lazy(loadLibraryChunk);
const DevTelemetryPage = lazy(loadDevTelemetryChunk);
const TwinProfile = lazy(loadTwinProfileChunk);
const PluginsAndEdgeCenter = lazy(loadPluginsChunk);

export default function InterviewWorkspace() {
  const english = useLocale() === "en";
  return (
    <InterviewAppearance key={getWorkspace()}>
      <ErrorBoundary
        title={english ? "Something went wrong in this view" : "当前视图遇到意外错误"}
        resetLabel={english ? "Reload view" : "重新加载视图"}
        fallbackMessage={english ? "Unknown error" : "未知错误"}
      >
        <Suspense
          fallback={
            <div
              className="cp-workspace-suspense"
              role="status"
              aria-label={english ? "Loading workbench…" : "正在打开工作台…"}
            >
              <SkeletonCard lines={3} />
            </div>
          }
        >
          <OnboardingProvider>
            <Routes>
              <Route path="/onboarding" element={<OnboardingWizard />} />
              <Route element={<InterviewShell />}>
                <Route
                  path="/chat/:sessionId?"
                  element={
                    <ChatWorkspace
                      renderExamConfig={(options) => <ExamConfiguration embedded {...options} />}
                    />
                  }
                />
                <Route path="/exam" element={<ExamWorkspace />} />
                <Route path="/twin" element={<TwinProfile />} />
                <Route path="/library/:section?" element={<Library />} />
                <Route path="/plugins" element={<PluginsAndEdgeCenter />} />
                <Route path="/settings" element={<InterviewSettings />} />
              </Route>
              <Route path="/voice" element={<BedsideVoicePage />} />
              <Route
                path="/exam/:attemptId"
                element={
                  <div className="ia-focus">
                    <ExamWorkspace />
                  </div>
                }
              />
              <Route
                path="/exam/:attemptId/report"
                element={
                  <div className="ia-focus">
                    <ExamWorkspace />
                  </div>
                }
              />
              <Route
                path="/dev/telemetry"
                element={
                  <OwnerOnlyRoute>
                    <DevTelemetryPage />
                  </OwnerOnlyRoute>
                }
              />
              <Route path="/settings/twin" element={<Navigate replace to="/twin" />} />
              <Route path="/settings/devices" element={<Navigate replace to="/settings?tab=devices" />} />
              <Route path="/competency" element={<Navigate replace to="/twin" />} />
              <Route path="*" element={<Navigate replace to="/chat" />} />
            </Routes>
            <SpotlightTour />
          </OnboardingProvider>
        </Suspense>
      </ErrorBoundary>
    </InterviewAppearance>
  );
}
