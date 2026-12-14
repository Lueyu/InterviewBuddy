/** 路由变化时静默上报 page_view(无视觉/交互影响)。公开零成本静态路由不触发任何 /api/v1/* 请求。 */
import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { activeTelemetryWorkspaceSlug, isEvalTelemetryContext } from '../interview/uxTelemetry';
import { isZeroCostPublicRoute } from '../public/editorialTheme';
import { pageView, track } from '../telemetry';

export default function TelemetryTracker() {
  const location = useLocation();
  const lastFired = useRef<{ path: string; at: number } | null>(null);
  useEffect(() => {
    const path = location.pathname;
    // React StrictMode 开发期会双调 effect; 同一路径短窗口内只上报一次, 避免重复计数
    const now = Date.now();
    if (lastFired.current && lastFired.current.path === path && now - lastFired.current.at < 800) return;
    lastFired.current = { path, at: now };
    const isEval = isEvalTelemetryContext();
    if (typeof window !== 'undefined') {
      (window as unknown as Record<string, unknown>).__CP_IS_EVAL__ = isEval;
    }
    if (!isEval && isZeroCostPublicRoute(path, location.search)) {
      return;
    }
    if (isEval) {
      track('page_view', path, {
        is_eval: true,
        workspace_slug: activeTelemetryWorkspaceSlug(),
      });
      return;
    }
    pageView(path);
  }, [location.pathname, location.search]);
  return null;
}
