import { feedbackReasonLabel, sourceLabel, statusLabel } from './consoleLabels';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  evalTelemetryApi,
  type EvalCalibrationSampleItem,
  type EvalCaseDetail,
  type EvalExportTasksBundle,
  type EvalJudgeVerdictLabel,
  type EvalOverviewData,
  type EvalRunDetailData,
  type EvalRunSummary,
  type EvalTaxonomyCategory,
  type EvalTicketStatus,
} from '../../api/evalTelemetry';
import { SkeletonGrid, SkeletonRows } from '../kit/MotionFeedback';

interface EvalConsoleTabProps { days: number; onToast: (msg: string) => void; onBadgeCountChange?: (count: number) => void; onOpenFeedbackTriage?: () => void; onOpenTrace?: (traceRef: string) => void; }

const TAXONOMY_LABELS: Record<EvalTaxonomyCategory, string> = {
  AUTH_TENANT_ISOLATION: '越权与租户隔离',
  GROUNDING_HALLUCINATION: '伪造引用与幻觉',
  REACT_TOOL_TRAJECTORY: '工具轨迹与越权',
  RAG_RETRIEVAL_RERANK: '检索召回与拒答',
  MEMORY_CONTEXT_DRIFT: '记忆污染与长程漂移',
  WORKFLOW_ROUTING_STATE: '路由与状态机',
  EXAM_SCORING_CONTRACT: '出卷与判分契约',
  STREAMING_PERSISTENCE_RELIABILITY: '流式与终态落盘',
  UI_VIEWPORT_INTERACTION: '双视口与交互阻断',
};

const ALL_TAXONOMIES = Object.keys(TAXONOMY_LABELS) as EvalTaxonomyCategory[];
const ALL_ATTRIBUTIONS = ['Deterministic Bug', 'Flaky', 'Infra-Env', 'Judge Failure'] as const;
const ALL_STATUSES: EvalTicketStatus[] = [
  'OPEN',
  'SELECTED',
  'FIXING',
  'RECHECKING',
  'VERIFIED_FIXED',
  'PROMOTED',
  'WONT_FIX',
];

function fmtPctRatio(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '--';
  return `${(val * 100).toFixed(1)}%`;
}

function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '--';
  if (val >= 1000) return `${(val / 1000).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${mm}-${dd} ${hh}:${mi}`;
}

function kappaLabel(score: number) {
  return score < 0.70 && score.toFixed(2) === "0.70" ? "κ < 0.70" : `κ = ${score.toFixed(2)}`;
}

function formatScreenshotRefs(paths: string[] | Record<string, string> | undefined): string[] {
  if (!paths) return [];
  if (Array.isArray(paths)) return paths.filter((p): p is string => typeof p === 'string' && p.length > 0);
  if (typeof paths === 'object') {
    return Object.entries(paths)
      .filter(([, v]) => typeof v === 'string' && v.length > 0)
      .map(([k, v]) => `${k}: ${v}`);
  }
  return [];
}

function statusPillClass(status: string): string {
  if (status === 'PROMOTED' || status === 'VERIFIED_FIXED' || status === 'PASS') return 'is-ok';
  if (status === 'REDLINE_FAIL' || status === 'FAILED' || status === 'BUDGET_ABORTED') return 'is-err';
  if (status === 'SELECTED' || status === 'FIXING' || status === 'RECHECKING' || status === 'FAIL') {
    return 'is-warn';
  }
  return '';
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* ignore clipboard permission failures */
  }
  return false;
}

interface DomainBreakdownStats {
  total?: number;
  passed?: number;
  pass_rate?: number;
  redlines?: number;
  e2e_p95_ms?: number;
}

function readL1Counts(
  l1: Record<string, unknown> | null | undefined,
): { passed: number; total: number } | null {
  if (!l1 || typeof l1 !== 'object') return null;
  const rec = l1 as Record<string, unknown>;
  if (typeof rec.passed === 'number' && typeof rec.total === 'number') {
    return { passed: rec.passed, total: rec.total };
  }
  const buckets = ['backend', 'frontend', 'benchmarks'] as const;
  let sumPassed = 0;
  let sumTotal = 0;
  let hasAny = false;
  for (const key of buckets) {
    const sub = rec[key];
    if (sub && typeof sub === 'object') {
      const subRec = sub as { passed?: unknown; total?: unknown };
      if (typeof subRec.total === 'number') {
        hasAny = true;
        sumTotal += subRec.total;
        sumPassed += typeof subRec.passed === 'number' ? subRec.passed : 0;
      }
    }
  }
  return hasAny ? { passed: sumPassed, total: sumTotal } : null;
}

function formatL1Summary(l1: Record<string, unknown> | null | undefined): string {
  if (!l1 || typeof l1 !== 'object') return 'L1: --';
  const rec = l1 as Record<string, unknown>;
  if (typeof rec.passed === 'number' && typeof rec.total === 'number') {
    return `L1: ${rec.passed}/${rec.total}`;
  }
  const backend = rec.backend as { passed?: number; total?: number } | undefined;
  const frontend = rec.frontend as { passed?: number; total?: number } | undefined;
  const bench = rec.benchmarks as { passed?: number; total?: number } | undefined;
  const parts: string[] = [];
  if (backend && typeof backend.total === 'number') parts.push(`Py ${backend.passed ?? 0}/${backend.total}`);
  if (frontend && typeof frontend.total === 'number') parts.push(`Web ${frontend.passed ?? 0}/${frontend.total}`);
  if (bench && typeof bench.total === 'number') parts.push(`Bench ${bench.passed ?? 0}/${bench.total}`);
  return parts.length > 0 ? `L1: ${parts.join(' · ')}` : 'L1: 已汇总';
}

function pickDefaultBaselineRunId(runs: EvalRunSummary[], currentSelectedId: string): string {
  if (runs.length < 2) return '';
  const selectedIdx = runs.findIndex((r) => r.run_id === currentSelectedId);
  if (selectedIdx >= 0) {
    if (selectedIdx + 1 < runs.length) return runs[selectedIdx + 1].run_id;
    if (selectedIdx - 1 >= 0) return runs[selectedIdx - 1].run_id;
  }
  return runs.find((r) => r.run_id !== currentSelectedId)?.run_id ?? '';
}

function fmtDeltaPp(after: number | null | undefined, before: number | null | undefined): string {
  if (
    after === null ||
    after === undefined ||
    before === null ||
    before === undefined ||
    !Number.isFinite(after) ||
    !Number.isFinite(before)
  ) {
    return '--';
  }
  const diffPp = (after - before) * 100;
  const sign = diffPp > 0 ? '+' : '';
  return `${sign}${diffPp.toFixed(1)}pp`;
}

function fmtDeltaInt(after: number | null | undefined, before: number | null | undefined): string {
  if (
    after === null ||
    after === undefined ||
    before === null ||
    before === undefined ||
    !Number.isFinite(after) ||
    !Number.isFinite(before)
  ) {
    return '--';
  }
  const diff = Math.round(after - before);
  const sign = diff > 0 ? '+' : '';
  return `${sign}${diff}`;
}

function fmtDeltaMs(after: number | null | undefined, before: number | null | undefined): string {
  if (
    after === null ||
    after === undefined ||
    before === null ||
    before === undefined ||
    !Number.isFinite(after) ||
    !Number.isFinite(before)
  ) {
    return '--';
  }
  const diff = after - before;
  const sign = diff > 0 ? '+' : diff < 0 ? '-' : '';
  const abs = Math.abs(diff);
  if (abs >= 1000) return `${sign}${(abs / 1000).toFixed(2)}s`;
  return `${sign}${Math.round(abs)}ms`;
}

function deltaToneClass(
  after: number | null | undefined,
  before: number | null | undefined,
  higherIsBetter: boolean,
): string {
  if (
    after === null ||
    after === undefined ||
    before === null ||
    before === undefined ||
    !Number.isFinite(after) ||
    !Number.isFinite(before)
  ) {
    return 'is-neutral';
  }
  if (Math.abs(after - before) < 1e-9) return 'is-neutral';
  const improved = higherIsBetter ? after > before : after < before;
  return improved ? 'is-better' : 'is-worse';
}

export function EvalConsoleTab({ days, onToast, onBadgeCountChange, onOpenFeedbackTriage, onOpenTrace }: EvalConsoleTabProps) {
  const [targetFilter, setTargetFilter] = useState<'all' | 'local' | 'ecs'>('all');
  const [overview, setOverview] = useState<EvalOverviewData | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string>('');
  const selectedRunIdRef = useRef<string>(selectedRunId);
  selectedRunIdRef.current = selectedRunId;
  const [loadedRun, setLoadedRun] = useState<EvalRunDetailData | null>(null);
  const runDetail = loadedRun?.run.run_id === selectedRunId ? loadedRun : null;
  const [detailError, setDetailError] = useState(false);
  const [baselineRunId, setBaselineRunId] = useState<string>('');
  const [baselineDetail, setBaselineDetail] = useState<EvalRunDetailData | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Filters for EV-xx Defect Table
  const [taxFilter, setTaxFilter] = useState<string>('all');
  const [attrFilter, setAttrFilter] = useState<string>('all');
  const [sevFilter, setSevFilter] = useState<string>('all');
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [selectedCodes, setSelectedCodes] = useState<string[]>([]);

  // Export Drawer & Case Inspector
  const [exportBundle, setExportBundle] = useState<EvalExportTasksBundle | null>(null);
  const [exportBusy, setExportBusy] = useState<boolean>(false);
  const [inspectedCase, setInspectedCase] = useState<EvalCaseDetail | null>(null);
  const [caseBusy, setCaseBusy] = useState<boolean>(false);

  // 3-Minute Human Calibration state
  const [calDrafts, setCalDrafts] = useState<
    Record<number, { human_verdict: EvalJudgeVerdictLabel; human_note: string }>
  >({});
  const [calBusy, setCalBusy] = useState<boolean>(false);

  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision((n) => n + 1);

  useEffect(() => {
    setOverview(null);
    setLoadedRun(null);
    setBaselineDetail(null);
  }, [days, targetFilter]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError(null);
    void evalTelemetryApi.overview({ days, target: targetFilter }).then((data) => {
      if (!active) return;
      setOverview(data);
      setLoadedRun(null);
      setBaselineDetail(null);
      const runs = data.runs ?? [];
      const previous = selectedRunIdRef.current;
      const selected = runs.some((r) => r.run_id === previous)
        ? previous : data.latest_run?.run_id || runs[0]?.run_id || '';
      selectedRunIdRef.current = selected;
      setSelectedRunId(selected);
      setBaselineRunId((cur) => {
        if (runs.length < 2) return '';
        if (cur && cur !== selected && runs.some((r) => r.run_id === cur)) return cur;
        return pickDefaultBaselineRunId(runs, selected);
      });
    }).catch((err) => {
      if (!active) return;
      setOverview(null);
      setLoadedRun(null);
      setBaselineDetail(null);
      setLoadError(err instanceof Error ? err.message : '加载测评看板失败');
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [days, targetFilter, revision]);

  useEffect(() => {
    setSelectedCodes([]);
    setCalDrafts({});
    setInspectedCase(null);
    setExportBundle(null);
  }, [selectedRunId, days, targetFilter]);

  useEffect(() => {
    setDetailError(false);
    if (!selectedRunId || !overview) return;
    let active = true;
    void evalTelemetryApi.getRun(selectedRunId).then((detail) => {
      if (!active) return;
      if (detail.run?.run_id === selectedRunId) setLoadedRun(detail);
      else setDetailError(true);
    }).catch(() => {
      if (active) setDetailError(true);
    });
    return () => { active = false; };
  }, [selectedRunId, overview]);

  const overviewRunCount = overview?.runs?.length ?? 0;

  useEffect(() => {
    if (!overview) return;
    if (overviewRunCount < 2) {
      if (baselineRunId) setBaselineRunId('');
      return;
    }
    if (!baselineRunId || baselineRunId === selectedRunId || !overview?.runs?.some((r) => r.run_id === baselineRunId)) {
      const nextBase = pickDefaultBaselineRunId(overview?.runs ?? [], selectedRunId);
      if (nextBase !== baselineRunId) setBaselineRunId(nextBase);
    }
  }, [overviewRunCount, overview, selectedRunId, baselineRunId]);

  useEffect(() => {
    if (overviewRunCount < 2 || !baselineRunId || baselineRunId === selectedRunId) {
      setBaselineDetail(null);
      return;
    }
    let active = true;
    void evalTelemetryApi
      .getRun(baselineRunId)
      .then((detail) => {
        if (active) setBaselineDetail(detail);
      })
      .catch(() => {
        if (active) setBaselineDetail(null);
      });
    return () => {
      active = false;
    };
  }, [overviewRunCount, baselineRunId, selectedRunId, overview]);

  const feedbackSnapshots = useMemo(
    () => overview?.feedback_snapshots ?? [],
    [overview],
  );
  const openSnapshotCount = useMemo(
    () => feedbackSnapshots.filter((sn) => sn.status !== 'RESOLVED' && sn.status !== 'DISMISSED').length,
    [feedbackSnapshots],
  );

  const activeRun: EvalRunSummary | null = useMemo(() => {
    if (runDetail?.run) return runDetail.run;
    if (selectedRunId && overview?.runs) {
      return overview.runs.find((r) => r.run_id === selectedRunId) ?? null;
    }
    return overview?.latest_run ?? overview?.runs?.[0] ?? null;
  }, [runDetail, selectedRunId, overview]);

  // The overview only carries tickets and calibration for the newest run.
  const latest = overview?.latest_run ?? overview?.runs?.[0];
  const fallback = latest?.run_id === selectedRunId ? overview : null;
  const allTickets = useMemo(
    () => runDetail?.tickets ?? fallback?.tickets ?? [],
    [runDetail, fallback],
  );
  const redlineTickets = useMemo(
    () => !runDetail && fallback?.redlines
      ? fallback.redlines
      : allTickets.filter((ticket) => ticket.is_redline),
    [runDetail, fallback, allTickets],
  );
  useEffect(() => {
    onBadgeCountChange?.(allTickets.filter((t) => t.status === 'OPEN' || t.status === 'SELECTED').length);
  }, [allTickets, onBadgeCountChange]);

  const filteredTickets = useMemo(() => {
    return allTickets.filter((t) => {
      if (taxFilter !== 'all' && t.taxonomy_category !== taxFilter) return false;
      if (attrFilter !== 'all' && t.failure_attribution !== attrFilter) return false;
      if (sevFilter !== 'all' && t.severity !== sevFilter) return false;
      if (statusFilter !== 'all' && t.status !== statusFilter) return false;
      return true;
    });
  }, [allTickets, taxFilter, attrFilter, sevFilter, statusFilter]);

  const calibrationQueue: EvalCalibrationSampleItem[] = useMemo(() => {
    const items = runDetail?.calibration_queue ?? fallback?.calibration_queue ?? [];
    return items.slice(0, 12);
  }, [runDetail, fallback]);

  const failures = activeRun?.redline_fail_count;
  const measured = activeRun && activeRun.total_cases > 0;
  const calibrated = activeRun?.judge_advisory === false
    && activeRun.judge_kappa != null && activeRun.judge_kappa >= 0.70;
  const gateSummary = () => {
    if (!activeRun) return loading ? '正在读取批次' : '暂无评测数据';
    if (activeRun.status === 'RUNNING') return '评测进行中';
    if (activeRun.status === 'BUDGET_ABORTED') return '已达预算上限，评测中止';
    if (activeRun.status === 'FAILED') return '批次失败，结果不完整';
    if (!measured) return '无有效用例';
    if (activeRun.status !== 'COMPLETED' || failures == null) return '结果待核实';
    return failures > 0 ? '触发红线，高分不能抵消' : '本批次未记录红线失败';
  };

  function toggleTicketSelect(code: string) {
    setSelectedCodes((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code],
    );
  }

  function toggleSelectAllFiltered() {
    const codes = filteredTickets.map((t) => t.ticket_code);
    const allSelected = codes.length > 0 && codes.every((c) => selectedCodes.includes(c));
    setSelectedCodes(allSelected ? [] : codes);
  }

  async function handleTicketStatusChange(code: string, nextStatus: EvalTicketStatus) {
    try {
      await evalTelemetryApi.patchTicketStatus(code, nextStatus);
      onToast(`缺陷单 ${code} 状态已更新为 ${statusLabel(nextStatus)}`);
      refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : `更新 ${code} 状态失败`);
    }
  }

  async function handleExportSelectedTasks() {
    if (selectedCodes.length === 0) {
      onToast('请先勾选至少一条 EV-xx 缺陷单');
      return;
    }
    setExportBusy(true);
    try {
      const res = await evalTelemetryApi.exportTicketTasks(selectedCodes, 'module');
      if (selectedRunId === selectedRunIdRef.current) setExportBundle(res);
      onToast(`已按模块生成 ${res.bundles.length} 组修复任务单`);
      refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '导出批量修复任务单失败');
    } finally {
      setExportBusy(false);
    }
  }

  async function handleInspectCase(caseId: number) {
    setCaseBusy(true);
    try {
      const detail = await evalTelemetryApi.getCase(caseId);
      if (selectedRunId === selectedRunIdRef.current) setInspectedCase(detail);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载用例详情失败');
    } finally {
      setCaseBusy(false);
    }
  }

  function setArbitrationChoice(verdictId: number, label: EvalJudgeVerdictLabel, note: string | null) {
    setCalDrafts((prev) => ({
      ...prev,
      [verdictId]: {
        human_verdict: label,
        human_note: prev[verdictId]?.human_note ?? note ?? '',
      },
    }));
  }

  function setArbitrationNote(verdictId: number, note: string) {
    setCalDrafts((prev) => {
      const existing = prev[verdictId];
      if (!existing) return prev;
      return {
        ...prev,
        [verdictId]: { ...existing, human_note: note },
      };
    });
  }

  async function handleSubmitCalibration() {
    if (!activeRun?.run_id) return;
    const items = Object.entries(calDrafts).map(([idStr, draft]) => ({
      verdict_id: Number(idStr),
      human_verdict: draft.human_verdict,
      human_note: draft.human_note.trim() || null,
    }));
    if (items.length === 0) {
      onToast('请先为至少 1 条抽样给出人工仲裁判定');
      return;
    }
    setCalBusy(true);
    try {
      const res = await evalTelemetryApi.submitCalibration(activeRun.run_id, items);
      const count = res.case_count ?? res.sample_size;
      const minimum = res.minimum_cases ?? 5;
      const result = res.kappa_defined === false ? '判定只有一类，无法计算 κ' : kappaLabel(res.cohens_kappa);
      const decision = count < minimum ? `需至少 ${minimum} 个不同用例`
        : res.advisory || res.kappa_defined === false ? '仍需复核' : '已校准';
      onToast(`已复核 ${count} 个用例，${result}，${decision}`);
      if (selectedRunIdRef.current === activeRun.run_id) setCalDrafts({});
      refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '提交人工仲裁校准失败');
    } finally {
      setCalBusy(false);
    }
  }

  const l1SummaryText = useMemo(
    () => formatL1Summary(activeRun?.l1_summary),
    [activeRun],
  );

  const baselineRun: EvalRunSummary | null = useMemo(() => {
    if (overviewRunCount < 2 || !baselineRunId || baselineRunId === selectedRunId) return null;
    if (baselineDetail?.run?.run_id === baselineRunId) return baselineDetail.run;
    return overview?.runs?.find((r) => r.run_id === baselineRunId) ?? null;
  }, [overviewRunCount, baselineRunId, selectedRunId, baselineDetail, overview]);

  const comparisonDomainRows = useMemo(() => {
    if (!activeRun || !baselineRun) return [];
    const afterMap = (activeRun.domain_breakdown ?? {}) as Record<string, DomainBreakdownStats>;
    const baseMap = (baselineRun.domain_breakdown ?? {}) as Record<string, DomainBreakdownStats>;
    const keys = Array.from(new Set([...Object.keys(baseMap), ...Object.keys(afterMap)])).sort();
    return keys.map((domain) => {
      const b = baseMap[domain] ?? {};
      const a = afterMap[domain] ?? {};
      const baseRate = typeof b.pass_rate === 'number' ? b.pass_rate : null;
      const afterRate = typeof a.pass_rate === 'number' ? a.pass_rate : null;
      const baseRed = typeof b.redlines === 'number' ? b.redlines : null;
      const afterRed = typeof a.redlines === 'number' ? a.redlines : null;
      return {
        domain,
        baseRate,
        afterRate,
        baseTotal: typeof b.total === 'number' ? b.total : null,
        basePassed: typeof b.passed === 'number' ? b.passed : null,
        afterTotal: typeof a.total === 'number' ? a.total : null,
        afterPassed: typeof a.passed === 'number' ? a.passed : null,
        baseRed,
        afterRed,
      };
    });
  }, [activeRun, baselineRun]);

  const baselineTicketsCount = useMemo(() => {
    if (!baselineDetail || baselineDetail.run?.run_id !== baselineRunId) return null;
    return baselineDetail.tickets?.length ?? 0;
  }, [baselineDetail, baselineRunId]);

  return (
    <div className="cp-dev-main-col" data-testid="dev-view-eval">
      {/* 1. Run Selector & Versioned Manifest Strip */}
      <section className="cp-dev-card cp-dev-eval-manifest" aria-label="测评批次与版本清单">
        <div className="cp-dev-eval-manifest-row">
          <div className="cp-dev-eval-manifest-controls">
            <div className="cp-dev-window-group" role="group" aria-label="测评目标环境筛选">
              {(['all', 'ecs', 'local'] as const).map((t) => (
                <button
                  key={t}
                  type="button"
                  className={`cp-dev-window-btn${targetFilter === t ? ' is-active' : ''}`}
                  onClick={() => setTargetFilter(t)}
                >
                  {t === 'all' ? '全部环境' : t === 'ecs' ? '云端' : '本地'}
                </button>
              ))}
            </div>

            <select
              className="cp-dev-select cp-dev-tabular"
              aria-label="选择测评批次"
              data-testid="eval-run-selector"
              value={selectedRunId}
              onChange={(e) => {
                const nextId = e.target.value;
                selectedRunIdRef.current = nextId;
                setSelectedRunId(nextId);
              }}
            >
              {(!overview?.runs || overview.runs.length === 0) && (
                <option value="">暂无测评批次</option>
              )}
              {(overview?.runs ?? []).map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id} · {r.target === 'ecs' ? '云端' : '本地'} · {r.tier === 'smoke' ? '冒烟' : r.tier === 'full' ? '完整' : '复查'} · {statusLabel(r.status)}
                </option>
              ))}
            </select>

            <button
              type="button"
              className="cp-dev-btn"
              onClick={refresh}
              disabled={loading}
            >
              {loading ? '刷新中…' : '刷新报告'}
            </button>
          </div>

          <div className="cp-dev-eval-manifest-pills cp-dev-tabular">
            {activeRun ? (
              <>
                <span className={`cp-dev-status-pill ${statusPillClass(activeRun.status)}`}>
                  {statusLabel(activeRun.status)}
                </span>
                <span className="cp-dev-eval-chip">
                  SHA: <code>{activeRun.release_sha?.slice(0, 7) || '--'}</code>
                </span>
                <span className="cp-dev-eval-chip">
                  模型: {(activeRun.target_models ?? []).join(' + ') || '--'}
                </span>
                <span className="cp-dev-eval-chip">
                  Judge: {activeRun.judge_mode} ({(activeRun.judge_models ?? []).join(', ') || '--'})
                </span>
                <span className="cp-dev-eval-chip is-ok">{l1SummaryText}</span>
                <span className="cp-dev-eval-chip">
                  时间: {fmtShortTime(activeRun.finished_at ?? activeRun.created_at)}
                </span>
              </>
            ) : (
              <span className="cp-dev-card-sub">
                这里仅显示评测报告。请在本机运行 <code>python scripts/eval/eval_cli.py smoke --target {targetFilter === 'ecs' ? 'ecs' : 'local'}</code>
              </span>
            )}
          </div>
        </div>
      </section>

      {detailError && <p role="alert" className="cp-dev-error-banner">当前批次的详情未能加载，请刷新报告。</p>}
      {loadError && (
        <div className="cp-dev-error-banner" role="alert">
          <span>加载 Eval 看板数据失败：{loadError}</span>
        </div>
      )}

      {/* 2. 5-Card Headline KPI Strip */}
      {loading && !overview ? (
        <SkeletonGrid cards={4} columns={4} label="正在加载测评指标…" />
      ) : (
        <div className="cp-dev-eval-kpi-grid">
          <article className="cp-dev-kpi-card">
            <span className="cp-dev-kpi-label">pass@1 / pass^3</span>
            <strong className="cp-dev-kpi-value cp-dev-tabular">
              {fmtPctRatio(activeRun?.pass_at_1)} / {fmtPctRatio(activeRun?.pass_pow_3)}
            </strong>
            <span className="cp-dev-kpi-sub cp-dev-tabular">
              结果不稳定率 {fmtPctRatio(activeRun?.flakiness_rate)}
            </span>
          </article>

          <article className="cp-dev-kpi-card">
            <span className="cp-dev-kpi-label">TTFT P50 / P95</span>
            <strong className="cp-dev-kpi-value cp-dev-tabular">
              {fmtMs(activeRun?.ttft_p50_ms)} / {fmtMs(activeRun?.ttft_p95_ms)}
            </strong>
            <span className="cp-dev-kpi-sub cp-dev-tabular">
              E2E P95: {fmtMs(activeRun?.e2e_p95_ms)}
            </span>
          </article>

          <article className="cp-dev-kpi-card">
            <span className="cp-dev-kpi-label">通过用例 / 总数</span>
            <strong className="cp-dev-kpi-value cp-dev-tabular">
              {measured ? `${activeRun.passed_cases} / ${activeRun.total_cases}` : '--'}
            </strong>
            <span className="cp-dev-kpi-sub cp-dev-tabular">
              用例通过率 {fmtPctRatio(measured ? activeRun.passed_cases / activeRun.total_cases : null)}
            </span>
          </article>

          <article
            className={`cp-dev-kpi-card${(failures ?? 0) > 0 ? ' is-redline-alert' : ''}`}
            data-testid="eval-kpi-redlines"
          >
            <span className="cp-dev-kpi-label">P0 红线拦截</span>
            <strong className="cp-dev-kpi-value cp-dev-tabular">
              {measured && failures != null ? `${failures} 条` : '--'}
            </strong>
            <span className="cp-dev-kpi-sub">
              {gateSummary()}
            </span>
          </article>

          <article className="cp-dev-kpi-card" data-testid="eval-kpi-kappa">
            <span className="cp-dev-kpi-label">评委一致性（κ）</span>
            <strong className="cp-dev-kpi-value cp-dev-tabular">
              {activeRun?.judge_kappa != null
                ? kappaLabel(activeRun.judge_kappa)
                : '未校准'}
            </strong>
            <span className="cp-dev-kpi-sub">
              <span
                className={`cp-dev-status-pill ${calibrated ? 'is-ok' : 'is-warn'}`}
                data-testid="eval-judge-advisory-badge"
              >
                {calibrated ? '已校准' : '需要人工复核'}
              </span>
            </span>
          </article>
        </div>
      )}

      {/* 2b. Before/After Run Comparison */}
      {overviewRunCount >= 2 && activeRun && (
        <section className="cp-dev-card" data-testid="eval-comparison-panel" aria-label="对比基准 Run">
          <div className="cp-dev-card-head">
            <div>
              <h3>对比基准 Run (Before / After)</h3>
              <span className="cp-dev-card-sub cp-dev-tabular">
                当前 {activeRun.run_id} vs 基准 {baselineRun?.run_id || '--'}
              </span>
            </div>
            <div className="cp-dev-eval-compare-controls">
              <label className="cp-dev-card-sub" htmlFor="eval-baseline-selector">
                对比基准 Run
              </label>
              <select
                id="eval-baseline-selector"
                className="cp-dev-select cp-dev-tabular"
                aria-label="对比基准 Run"
                data-testid="eval-baseline-selector"
                value={baselineRunId}
                onChange={(e) => setBaselineRunId(e.target.value)}
              >
                {(overview?.runs ?? [])
                  .filter((r) => r.run_id !== selectedRunId)
                  .map((r) => (
                    <option key={r.run_id} value={r.run_id}>
                      {r.run_id} · {r.target} · {r.tier}
                    </option>
                  ))}
              </select>
            </div>
          </div>

          {baselineRun && (
            <>
              <div className="cp-dev-eval-compare-grid">
                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">pass@1</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {fmtPctRatio(baselineRun.pass_at_1)} → <strong>{fmtPctRatio(activeRun.pass_at_1)}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.pass_at_1, baselineRun.pass_at_1, true)}`}
                    >
                      {fmtDeltaPp(activeRun.pass_at_1, baselineRun.pass_at_1)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">pass^3</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {fmtPctRatio(baselineRun.pass_pow_3)} → <strong>{fmtPctRatio(activeRun.pass_pow_3)}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.pass_pow_3, baselineRun.pass_pow_3, true)}`}
                    >
                      {fmtDeltaPp(activeRun.pass_pow_3, baselineRun.pass_pow_3)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">通过用例</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {baselineRun.passed_cases}/{baselineRun.total_cases} →{' '}
                      <strong>
                        {activeRun.passed_cases}/{activeRun.total_cases}
                      </strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.passed_cases, baselineRun.passed_cases, true)}`}
                    >
                      {fmtDeltaInt(activeRun.passed_cases, baselineRun.passed_cases)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">P0 红线拦截</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {baselineRun.redline_fail_count} → <strong>{activeRun.redline_fail_count}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.redline_fail_count, baselineRun.redline_fail_count, false)}`}
                    >
                      {fmtDeltaInt(activeRun.redline_fail_count, baselineRun.redline_fail_count)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">TTFT P50 / P95</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {fmtMs(baselineRun.ttft_p50_ms)}/{fmtMs(baselineRun.ttft_p95_ms)} →{' '}
                      <strong>
                        {fmtMs(activeRun.ttft_p50_ms)}/{fmtMs(activeRun.ttft_p95_ms)}
                      </strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.ttft_p95_ms, baselineRun.ttft_p95_ms, false)}`}
                    >
                      P95 {fmtDeltaMs(activeRun.ttft_p95_ms, baselineRun.ttft_p95_ms)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">E2E P95</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {fmtMs(baselineRun.e2e_p95_ms)} → <strong>{fmtMs(activeRun.e2e_p95_ms)}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.e2e_p95_ms, baselineRun.e2e_p95_ms, false)}`}
                    >
                      {fmtDeltaMs(activeRun.e2e_p95_ms, baselineRun.e2e_p95_ms)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">Flakiness 抖动率</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {fmtPctRatio(baselineRun.flakiness_rate)} →{' '}
                      <strong>{fmtPctRatio(activeRun.flakiness_rate)}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(activeRun.flakiness_rate, baselineRun.flakiness_rate, false)}`}
                    >
                      {fmtDeltaPp(activeRun.flakiness_rate, baselineRun.flakiness_rate)}
                    </span>
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile">
                  <span className="cp-dev-eval-compare-label">L1 门禁</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {formatL1Summary(baselineRun.l1_summary)} → <strong>{l1SummaryText}</strong>
                    </span>
                    {(() => {
                      const bL1 = readL1Counts(baselineRun.l1_summary);
                      const aL1 = readL1Counts(activeRun.l1_summary);
                      return (
                        <span
                          className={`cp-dev-eval-delta ${deltaToneClass(aL1?.passed ?? null, bL1?.passed ?? null, true)}`}
                        >
                          {fmtDeltaInt(aL1?.passed ?? null, bL1?.passed ?? null)}
                        </span>
                      );
                    })()}
                  </div>
                </div>

                <div className="cp-dev-eval-compare-tile" data-testid="eval-ticket-count-delta">
                  <span className="cp-dev-eval-compare-label">EV-xx 缺陷单数</span>
                  <div className="cp-dev-eval-compare-vals cp-dev-tabular">
                    <span>
                      {baselineTicketsCount != null ? baselineTicketsCount : '--'} →{' '}
                      <strong>{allTickets.length}</strong>
                    </span>
                    <span
                      className={`cp-dev-eval-delta ${deltaToneClass(allTickets.length, baselineTicketsCount, false)}`}
                    >
                      {fmtDeltaInt(allTickets.length, baselineTicketsCount)}
                    </span>
                  </div>
                </div>
              </div>

              {comparisonDomainRows.length > 0 && (
                <div className="cp-dev-table-wrap">
                  <table className="cp-dev-table" data-testid="eval-domain-deltas">
                    <thead>
                      <tr>
                        <th>评测域</th>
                        <th>基准通过率</th>
                        <th>当前通过率</th>
                        <th>通过率变化</th>
                        <th>基准红线</th>
                        <th>当前红线</th>
                        <th>红线变化</th>
                      </tr>
                    </thead>
                    <tbody>
                      {comparisonDomainRows.map((row) => (
                        <tr key={row.domain}>
                          <td className="cp-dev-tabular">
                            <strong>{row.domain}</strong>
                          </td>
                          <td className="cp-dev-tabular">
                            {fmtPctRatio(row.baseRate)}
                            {row.baseTotal != null ? ` (${row.basePassed ?? 0}/${row.baseTotal})` : ''}
                          </td>
                          <td className="cp-dev-tabular">
                            {fmtPctRatio(row.afterRate)}
                            {row.afterTotal != null ? ` (${row.afterPassed ?? 0}/${row.afterTotal})` : ''}
                          </td>
                          <td className="cp-dev-tabular">
                            <span
                              className={`cp-dev-eval-delta ${deltaToneClass(row.afterRate, row.baseRate, true)}`}
                            >
                              {fmtDeltaPp(row.afterRate, row.baseRate)}
                            </span>
                          </td>
                          <td className="cp-dev-tabular">{row.baseRed ?? '--'}</td>
                          <td className="cp-dev-tabular">{row.afterRed ?? '--'}</td>
                          <td className="cp-dev-tabular">
                            <span
                              className={`cp-dev-eval-delta ${deltaToneClass(row.afterRed, row.baseRed, false)}`}
                            >
                              {fmtDeltaInt(row.afterRed, row.baseRed)}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {/* 3. P0 Redline Pinboard */}
      {redlineTickets.length > 0 && (
        <section className="cp-dev-eval-redline-board" data-testid="eval-redline-pinboard">
          <div className="cp-dev-card-head">
            <div className="cp-dev-eval-redline-head">
              <span className="cp-dev-status-pill is-err">P0 不可补偿红线置顶</span>
              <h3>红线失败需逐项复核，高分不能抵消</h3>
            </div>
            <span className="cp-dev-card-sub cp-dev-tabular">{redlineTickets.length} 项置顶拦截</span>
          </div>
          <div className="cp-dev-eval-redline-grid">
            {redlineTickets.map((rl) => {
              const sampleCaseId = rl.sample_case_ids?.[0];
              const clickable = sampleCaseId != null;
              return (
                <article
                  key={rl.ticket_code}
                  className={`cp-dev-eval-redline-card${clickable ? ' is-clickable' : ''}`}
                  role={clickable ? 'button' : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  onClick={clickable ? () => void handleInspectCase(sampleCaseId) : undefined}
                  onKeyDown={
                    clickable
                      ? (e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            void handleInspectCase(sampleCaseId);
                          }
                        }
                      : undefined
                  }
                >
                  <div className="cp-dev-eval-redline-top">
                    <strong className="cp-dev-tabular">{rl.ticket_code}</strong>
                    {rl.redline_code && (
                      <span className="cp-dev-status-pill is-err">{rl.redline_code}</span>
                    )}
                    <span className="cp-dev-eval-chip">{rl.module_target}</span>
                    <span className={`cp-dev-status-pill ${statusPillClass(rl.status)}`}>
                      {statusLabel(rl.status)}
                    </span>
                  </div>
                  <p className="cp-dev-eval-redline-title">{rl.title}</p>
                  <div className="cp-dev-eval-redline-foot">
                    <span className="cp-dev-card-sub cp-dev-tabular">
                      涉及用例 {rl.case_count} 个 · {rl.failure_attribution}
                    </span>
                    {clickable && (
                      <span className="cp-dev-btn" aria-hidden="true">
                        查看证据与截图
                      </span>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      )}

      {/* 4. Main Split: Left (EV-xx Table + Export Drawer) | Right (3-Min Calibration + Feedback Pool) */}
      <div className="cp-dev-eval-split">
        <div className="cp-dev-eval-left">
          <section className="cp-dev-card">
            <div className="cp-dev-card-head">
              <div>
                <h3>9 类 Bad Case 聚类缺陷单 (EV-xx)</h3>
                <span className="cp-dev-card-sub">
                  按 9 类 Taxonomy 聚类 · 勾选后按模块导出批量修复任务单
                </span>
              </div>
              <div className="cp-dev-eval-table-actions">
                <button
                  type="button"
                  className="cp-dev-btn cp-dev-btn-primary"
                  data-testid="eval-export-selected-btn"
                  disabled={exportBusy || selectedCodes.length === 0}
                  onClick={() => void handleExportSelectedTasks()}
                >
                  {exportBusy
                    ? '生成中…'
                    : `导出选中模块批量修复任务单 (${selectedCodes.length})`}
                </button>
              </div>
            </div>

            {/* Filter Strip */}
            <div className="cp-dev-eval-filters">
              <select
                className="cp-dev-select"
                aria-label="按 9 类 Taxonomy 筛选"
                value={taxFilter}
                onChange={(e) => setTaxFilter(e.target.value)}
              >
                <option value="all">全部 9 类 Taxonomy</option>
                {ALL_TAXONOMIES.map((cat) => (
                  <option key={cat} value={cat}>
                    {cat} · {TAXONOMY_LABELS[cat]}
                  </option>
                ))}
              </select>

              <select
                className="cp-dev-select"
                aria-label="按失败归因筛选"
                value={attrFilter}
                onChange={(e) => setAttrFilter(e.target.value)}
              >
                <option value="all">全部 4 类归因</option>
                {ALL_ATTRIBUTIONS.map((attr) => (
                  <option key={attr} value={attr}>
                    {attr}
                  </option>
                ))}
              </select>

              <select
                className="cp-dev-select"
                aria-label="按严重度筛选"
                value={sevFilter}
                onChange={(e) => setSevFilter(e.target.value)}
              >
                <option value="all">全部严重度</option>
                <option value="P0">P0</option>
                <option value="P1">P1</option>
                <option value="P2">P2</option>
              </select>

              <select
                className="cp-dev-select"
                aria-label="按缺陷状态筛选"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">全部状态</option>
                {ALL_STATUSES.map((st) => (
                  <option key={st} value={st}>
                    {statusLabel(st)}
                  </option>
                ))}
              </select>
            </div>

            <div className="cp-dev-table-wrap">
              <table className="cp-dev-table" data-testid="eval-tickets-table">
                <thead>
                  <tr>
                    <th>
                      <input
                        type="checkbox"
                        aria-label="全选当前筛选缺陷单"
                        checked={
                          filteredTickets.length > 0 &&
                          filteredTickets.every((t) => selectedCodes.includes(t.ticket_code))
                        }
                        onChange={toggleSelectAllFiltered}
                      />
                    </th>
                    <th>编号</th>
                    <th>严重度</th>
                    <th>9 类 Taxonomy &amp; 归因</th>
                    <th>模块</th>
                    <th>缺陷摘要</th>
                    <th>状态 / 回归沉淀</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {loading && filteredTickets.length === 0 ? (
                    <tr>
                      <td colSpan={8}>
                        <SkeletonRows rows={4} compact label="正在加载缺陷单…" />
                      </td>
                    </tr>
                  ) : filteredTickets.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="cp-dev-empty">
                        暂无匹配的 EV-xx 缺陷单
                      </td>
                    </tr>
                  ) : (
                    filteredTickets.map((tk) => {
                      const checked = selectedCodes.includes(tk.ticket_code);
                      return (
                        <tr key={tk.ticket_code} className={checked ? 'is-selected' : ''}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`选择 ${tk.ticket_code}`}
                              data-testid={`eval-ticket-checkbox-${tk.ticket_code}`}
                              checked={checked}
                              onChange={() => toggleTicketSelect(tk.ticket_code)}
                            />
                          </td>
                          <td className="cp-dev-tabular">
                            <strong>{tk.ticket_code}</strong>
                          </td>
                          <td>
                            <span className={`cp-dev-status-pill ${tk.is_redline || tk.severity === 'P0' ? 'is-err' : 'is-warn'}`}>
                              {tk.is_redline ? `${tk.severity} REDLINE` : tk.severity}
                            </span>
                          </td>
                          <td>
                            <div className="cp-dev-eval-cell-stack">
                              <code>{tk.taxonomy_category}</code>
                              <span className="cp-dev-card-sub">{tk.failure_attribution}</span>
                            </div>
                          </td>
                          <td>
                            <span className="cp-dev-eval-chip">{tk.module_target}</span>
                          </td>
                          <td>
                            <div className="cp-dev-eval-cell-stack">
                              <span>{tk.title}</span>
                              <span className="cp-dev-card-sub cp-dev-tabular">
                                用例数 {tk.case_count}
                                {tk.related_files?.length ? ` · ${tk.related_files[0]}` : ''}
                              </span>
                            </div>
                          </td>
                          <td>
                            <div className="cp-dev-eval-cell-stack">
                              <select
                                className="cp-dev-select cp-dev-eval-status-select"
                                aria-label={`${tk.ticket_code} 状态`}
                                value={tk.status}
                                onChange={(e) =>
                                  void handleTicketStatusChange(
                                    tk.ticket_code,
                                    e.target.value as EvalTicketStatus,
                                  )
                                }
                              >
                                {ALL_STATUSES.filter((st) => st !== 'PROMOTED' || tk.status === 'PROMOTED').map((st) => (
                                  <option key={st} value={st}>
                                    {statusLabel(st)}
                                  </option>
                                ))}
                              </select>
                              {tk.status === 'PROMOTED' && (
                                <span
                                  className="cp-dev-status-pill is-ok"
                                  data-testid={`eval-promoted-badge-${tk.ticket_code}`}
                                >
                                  已沉淀回归集 ({tk.promoted_case_keys?.length ?? 0})
                                </span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div className="cp-dev-eval-row-btns">
                              {tk.sample_case_ids?.[0] != null && (
                                <button
                                  type="button"
                                  className="cp-dev-btn"
                                  disabled={caseBusy}
                                  onClick={() => void handleInspectCase(tk.sample_case_ids[0])}
                                >
                                  详情
                                </button>
                              )}
                              <button
                                type="button"
                                className="cp-dev-btn"
                                onClick={() =>
                                  void copyText(
                                    `python scripts/eval/eval_cli.py recheck ${tk.ticket_code}`,
                                  ).then((ok) =>
                                    onToast(ok ? `已复制 recheck ${tk.ticket_code} 命令` : '复制失败'),
                                  )
                                }
                              >
                                复制复测命令
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* Batch Fix Export Drawer */}
          {exportBundle && (
            <section className="cp-dev-card cp-dev-eval-export-drawer" data-testid="eval-export-drawer">
              <div className="cp-dev-card-head">
                <div>
                  <h3>分模块批量修复任务单导出预览</h3>
                  <span className="cp-dev-card-sub">
                    已合并 {exportBundle.bundles.length} 个模块 · 含精确 recheck 闭环验收命令
                  </span>
                </div>
                <div className="cp-dev-eval-table-actions">
                  <button
                    type="button"
                    className="cp-dev-btn cp-dev-btn-primary"
                    onClick={() => {
                      const md =
                        exportBundle.combined_markdown ||
                        exportBundle.bundles.map((b) => b.markdown).join('\n\n---\n\n');
                      void copyText(md).then((ok) =>
                        onToast(ok ? '已复制完整 Markdown 修复任务包' : '复制失败'),
                      );
                    }}
                  >
                    复制全部 Markdown
                  </button>
                  <button
                    type="button"
                    className="cp-dev-btn"
                    onClick={() => setExportBundle(null)}
                  >
                    收起
                  </button>
                </div>
              </div>
              <div className="cp-dev-eval-bundle-list">
                {exportBundle.bundles.map((b) => (
                  <article key={b.key} className="cp-dev-eval-bundle-card">
                    <div className="cp-dev-eval-bundle-head">
                      <strong>Module: {b.module_target}</strong>
                      <span className="cp-dev-eval-chip cp-dev-tabular">
                        {b.ticket_codes.join(', ')}
                      </span>
                      <button
                        type="button"
                        className="cp-dev-btn"
                        onClick={() =>
                          void copyText(b.markdown).then((ok) =>
                            onToast(ok ? `已复制 ${b.module_target} 修复单` : '复制失败'),
                          )
                        }
                      >
                        复制该模块
                      </button>
                    </div>
                    {b.recheck_commands?.length > 0 && (
                      <div className="cp-dev-eval-recheck-cmds">
                        {b.recheck_commands.map((cmd) => (
                          <code key={cmd}>{cmd}</code>
                        ))}
                      </div>
                    )}
                    <pre className="cp-dev-pre cp-dev-eval-bundle-md">{b.markdown}</pre>
                  </article>
                ))}
              </div>
            </section>
          )}

          {/* Case Detail Inspector */}
          {inspectedCase && (
            <section className="cp-dev-card" data-testid="eval-case-inspector">
              <div className="cp-dev-card-head">
                <div>
                  <h3>
                    用例详情：{inspectedCase.scenario_id} (#t{inspectedCase.trial_index} ·{' '}
                    {inspectedCase.target_model})
                  </h3>
                  <span className="cp-dev-card-sub cp-dev-tabular">
                    判定：{statusLabel(inspectedCase.verdict)} · TTFT {fmtMs(inspectedCase.ttft_ms)} · Trace:{' '}
                    {inspectedCase.otel_trace_id && onOpenTrace ? (
                      <button type="button" className="cp-dev-link-btn cp-dev-tabular" onClick={() => onOpenTrace(inspectedCase.otel_trace_id!)}>
                        {inspectedCase.otel_trace_id.slice(0, 14)}… →
                      </button>
                    ) : (
                      inspectedCase.otel_trace_id || '--'
                    )}
                  </span>
                </div>
                <button
                  type="button"
                  className="cp-dev-btn"
                  onClick={() => setInspectedCase(null)}
                >
                  关闭详情
                </button>
              </div>
              {formatScreenshotRefs(inspectedCase.screenshot_paths).length > 0 && (
                <div className="cp-dev-eval-shots">
                  {formatScreenshotRefs(inspectedCase.screenshot_paths).map((shot) => (
                    <span key={shot} className="cp-dev-eval-chip cp-dev-tabular">
                      截图 · {shot}
                    </span>
                  ))}
                </div>
              )}
              <pre className="cp-dev-pre">
                {JSON.stringify(
                  {
                    trajectory_metrics: inspectedCase.trajectory_metrics,
                    constraint_checks: inspectedCase.constraint_checks,
                    judge_verdicts: inspectedCase.judge_verdicts,
                    judge_packet: inspectedCase.judge_packet,
                  },
                  null,
                  2,
                )}
              </pre>
            </section>
          )}
        </div>

        {/* Right Column: 3-Min Human Arbitration + Daily Feedback Snapshots */}
        <aside className="cp-dev-eval-right">
          {/* 5. 3-Minute Human Arbitration Calibration Widget */}
          <section className="cp-dev-card" data-testid="eval-calibration-widget">
            <div className="cp-dev-card-head">
              <div>
                <h3>人工复核与评委校准</h3>
                <span className="cp-dev-card-sub">
                  先独立判断，再对照评委。至少复核 5 个不同用例，且 κ ≥ 0.70。
                </span>
              </div>
              <button
                type="button"
                className="cp-dev-btn cp-dev-btn-primary"
                data-testid="eval-submit-calibration-btn"
                disabled={calBusy || Object.keys(calDrafts).length === 0}
                onClick={() => void handleSubmitCalibration()}
              >
                {calBusy ? '计算中…' : `提交仲裁 (${Object.keys(calDrafts).length})`}
              </button>
            </div>

            {loading && calibrationQueue.length === 0 ? (
              <SkeletonRows rows={2} compact label="正在加载待复核的评委样本…" />
            ) : calibrationQueue.length === 0 ? (
              <p className="cp-dev-empty">当前批次暂无待复核的评委样本。</p>
            ) : (
              <div className="cp-dev-eval-cal-list">
                {calibrationQueue.map((item) => {
                  const draft = calDrafts[item.verdict_id]?.human_verdict ?? item.human_verdict;
                  const shots = item.human_verdict ? formatScreenshotRefs(item.screenshot_paths) : [];
                  return (
                    <article
                      key={item.verdict_id}
                      className="cp-dev-eval-cal-card"
                      data-testid={`eval-cal-item-${item.verdict_id}`}
                    >
                      <div className="cp-dev-eval-cal-head">
                        <strong className="cp-dev-tabular">
                          {item.scenario_id} · 第 {item.trial_index} 次
                        </strong>
                        {item.human_verdict && (
                          <div className="cp-dev-eval-cal-badges">
                            <span className={`cp-dev-status-pill ${statusPillClass(item.judge_verdict)}`}>
                              评委判定为{statusLabel(item.judge_verdict)}
                            </span>
                            {item.advisory && <span className="cp-dev-status-pill is-warn">需要复核</span>}
                          </div>
                        )}
                      </div>
                      {item.prompt_preview && <p className="cp-dev-eval-cal-evidence"><strong>提问 </strong>{item.prompt_preview}</p>}
                      {item.assistant_preview && <p className="cp-dev-eval-cal-evidence"><strong>回答 </strong>{item.assistant_preview}</p>}
                      {item.human_verdict ? (
                        <p className="cp-dev-eval-cal-evidence">
                          {item.target_model} · {item.evidence_span || '评委未提供引用'}
                        </p>
                      ) : !item.assistant_preview && (
                        <p className="cp-dev-eval-cal-evidence">没有回答预览，请打开详情核对原文。详情包含评委意见。</p>
                      )}

                      {shots.length > 0 && (
                        <div className="cp-dev-eval-shots">
                          {shots.map((s) => (
                            <span key={s} className="cp-dev-eval-chip cp-dev-tabular">
                              {s}
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="cp-dev-eval-cal-actions" role="group" aria-label="人工仲裁判定">
                        {(['PASS', 'FAIL', 'REDLINE_FAIL'] as const).map((lbl) => (
                          <button
                            key={lbl}
                            type="button"
                            className={`cp-dev-btn cp-dev-eval-arb-btn${draft === lbl ? ` is-active is-${lbl.toLowerCase()}` : ''}`}
                            aria-pressed={draft === lbl}
                            onClick={() => setArbitrationChoice(item.verdict_id, lbl, item.human_note)}
                          >
                            {statusLabel(lbl)}
                          </button>
                        ))}
                        <button
                          type="button"
                          className="cp-dev-btn"
                          onClick={() => void handleInspectCase(item.eval_case_id)}
                        >
                          查看详情（含评委意见）
                        </button>
                      </div>

                      {calDrafts[item.verdict_id] && (
                        <input
                          type="text"
                          className="cp-dev-input"
                          aria-label="人工复核备注"
                          placeholder="可选仲裁备注（如误判原因）…"
                          value={calDrafts[item.verdict_id].human_note}
                          onChange={(e) => setArbitrationNote(item.verdict_id, e.target.value)}
                        />
                      )}
                    </article>
                  );
                })}
              </div>
            )}
          </section>

          {/* 6. Compact Feedback Triage Summary & Jump Link */}
          <section className="cp-dev-card" data-testid="eval-feedback-snapshots">
            <div className="cp-dev-card-head">
              <div>
                <h3>用户反馈分诊入口</h3>
                <span className="cp-dev-card-sub cp-dev-tabular">
                  {loading && !overview
                    ? '正在统计反馈快照…'
                    : `近 ${days} 天共 ${feedbackSnapshots.length} 条，待处理 ${openSnapshotCount} 条`}
                </span>
              </div>
              {onOpenFeedbackTriage && (
                <button
                  type="button"
                  className="cp-dev-btn is-sm"
                  data-testid="eval-open-feedback-triage-btn"
                  onClick={onOpenFeedbackTriage}
                >
                  前往处理 →
                </button>
              )}
            </div>

            {loading && !overview ? (
              <SkeletonRows rows={2} compact label="正在加载反馈摘要…" />
            ) : feedbackSnapshots.length === 0 ? (
              <p className="cp-dev-empty">当前窗口暂无用户反馈抓拍。</p>
            ) : (
              <div className="cp-dev-eval-snap-list">
                {feedbackSnapshots.slice(0, 2).map((sn) => (
                  <article key={sn.id} className="cp-dev-eval-snap-card">
                    <div className="cp-dev-eval-snap-head">
                      <span className="cp-dev-tag-chip">{sourceLabel(sn.source_kind)}</span>
                      <span
                        className={
                          sn.status === 'NEW'
                            ? 'cp-dev-status-pill is-warn'
                            : 'cp-dev-tag-chip'
                        }
                      >
                        {statusLabel(sn.status)}
                      </span>
                      {sn.reason_tag && <span className="cp-dev-tag-chip">{feedbackReasonLabel(sn.reason_tag)}</span>}
                      {sn.is_eval && <span className="cp-dev-tag-chip">评测流量</span>}
                      <span className="cp-dev-card-sub cp-dev-tabular">{fmtShortTime(sn.created_at)}</span>
                    </div>
                    {sn.note && <p className="cp-dev-eval-snap-note">{sn.note}</p>}
                  </article>
                ))}
              </div>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}
