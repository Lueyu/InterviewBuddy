import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, normalizeError } from "../../api/client";
import { SkeletonArticle } from "../kit/MotionFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import { ButtonLink, chatPromptLink, dateText } from "./ui";

export interface ProjectAutopilotStatus {
  user_status?: string;
  latest_run?: { status: string } | null;
  latest_valid_report?: { id: number } | null;
}

interface Citation {
  path: string;
  line_start: number;
  line_end: number;
}

interface ProjectReport {
  project_id: number;
  report?: {
    as_of?: string;
    summary?: string;
    source?: string;
    coverage_status?: string;
    freshness?: string;
    report?: {
      sections?: Array<{ key?: string; title?: string; body?: string }>;
      decisions?: Array<{ title: string; rationale?: string; tradeoff?: string; citations?: Citation[] }>;
      weak_points?: Array<{ claim: string; followups?: string[]; evidence?: Citation[] }>;
    };
    source_excerpts?: Array<{ path?: string; start_line?: number; end_line?: number; text?: string }>;
  } | null;
  partial_preview?: {
    modules?: Array<{ name?: string; summary?: string }>;
  } | null;
}

export function localizeScanSummary(summary: string): string {
  return summary.replace(
    /^Fast local scan of .+ at [a-f0-9]{12} \((\d+) files, (\d+) symbols\)\.$/,
    "本机已扫描 $1 个文件，识别出 $2 个代码符号。",
  );
}

function Sources({ items }: { items?: Citation[] }) {
  if (!items?.length) return null;
  return (
    <div className="cp-proj-sources" aria-label="本机源码位置">
      {items.map((ref, i) => (
        <code key={i}>
          {ref.path}:L{ref.line_start}{ref.line_end > ref.line_start ? `–L${ref.line_end}` : ""}
        </code>
      ))}
    </div>
  );
}

export function ProjectDeepReportDrawer({
  projectId,
  projectName,
  onClose,
}: {
  projectId: number;
  projectName: string;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState("");
  const [data, setData] = useState<ProjectReport | null>(null);

  useEffect(() => {
    const panel = dialog.current;
    panel?.showModal();
    const ctrl = new AbortController();
    setData(null);
    setError("");
    void api.get<ProjectReport>(`/projects/${projectId}/report`, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        if (res?.project_id !== projectId) throw new Error("未能核对项目归属，请关闭后重试。");
        setData(res);
      })
      .catch((reason) => {
        if (!ctrl.signal.aborted) setError(normalizeError(reason)?.message || "项目报告加载失败");
      });
    return () => {
      ctrl.abort();
      panel?.close();
    };
  }, [projectId]);

  const report = data?.project_id === projectId ? data.report : null;
  const fromCard = report?.source === "card_import";
  const fast = report?.coverage_status === "FAST";
  const sections = report?.report?.sections ?? [];
  const excerpts = (report?.source_excerpts ?? []).slice(0, 8);
  const decisions = report?.report?.decisions ?? [];
  const probes = report?.report?.weak_points ?? [];
  const partialModules = data?.partial_preview?.modules ?? [];
  const label = fromCard ? (fast ? "本机快速扫描" : "本机分析") : "历史报告";

  return (
    <dialog
      className="cp-proj-report"
      ref={dialog}
      aria-label={`${projectName} 项目报告`}
      data-testid="project-deep-report-drawer"
      onCancel={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="cp-proj-report-content">
        <header>
          <div>
            <h2>{projectName}</h2>
            {report && <span className="ial-muted">
              {label}{report.as_of ? ` · ${dateText(report.as_of)}` : ""}
              {report.freshness && report.freshness !== "CURRENT" && " · 请核对版本"}
            </span>}
          </div>
          <button type="button" className="ial-button" onClick={onClose} aria-label="关闭项目报告">
            <X size={17} aria-hidden="true" />
          </button>
        </header>
        {!data && !error && <SkeletonArticle label="正在读取项目报告…" />}
        {error && <p role="alert">{error}</p>}
        {report?.summary && <UnifiedProse text={localizeScanSummary(report.summary)} allowLinks={false} />}
        {data && !report && !partialModules.length && (
          <p>尚未同步项目卡或生成报告。旧版扫描任务已停止，现有项目资料仍可用于练习。</p>
        )}

        <div className="ial-actions">
          <ButtonLink to={chatPromptLink(`/grill ${projectName}`, { projectId })} primary>
            开始项目追问
          </ButtonLink>
          <ButtonLink to={chatPromptLink(
            `请根据「${projectName}」已同步的证据，梳理核心设计取舍、潜在薄弱点和三分钟面试讲法。请标明缺少依据的部分。`,
            { projectId },
          )}>
            梳理面试讲法
          </ButtonLink>
        </div>

        {decisions.length > 0 && (
          <section>
            <h3>设计取舍</h3>
            {decisions.map((item, i) => (
              <details key={i}>
                <summary>{item.title}</summary>
                {item.rationale && <UnifiedProse text={item.rationale} allowLinks={false} />}
                {item.tradeoff && <UnifiedProse text={item.tradeoff} allowLinks={false} />}
                <Sources items={item.citations} />
              </details>
            ))}
          </section>
        )}

        {probes.length > 0 && (
          <section>
            <h3>{fast ? "源码索引与自查" : "面试追问"}</h3>
            {probes.map((probe, i) => (
              <details key={i}>
                <summary>{probe.claim.replace(/^Symbol (.+) in (.+) handles core logic$/, "源码索引 · $2 中的 $1")}</summary>
                {probe.followups?.map((q, j) => <UnifiedProse key={j} text={q} allowLinks={false} />)}
                <Sources items={probe.evidence} />
              </details>
            ))}
          </section>
        )}

        {sections.map((sec, i) => (
          <section key={sec.key || i}>
            {sec.title && <h3>{sec.title}</h3>}
            {sec.body && <UnifiedProse text={sec.body} allowLinks={false} />}
          </section>
        ))}

        {!sections.length && partialModules.length > 0 && (
          <section>
            <h3>历史分析中已完成的模块</h3>
            {partialModules.map((mod, idx) => (
              <details key={idx}>
                <summary>{mod.name || `模块 ${idx + 1}`}</summary>
                {mod.summary && <UnifiedProse text={mod.summary} allowLinks={false} />}
              </details>
            ))}
          </section>
        )}

        {excerpts.length > 0 && (
          <section>
            <h3>源码摘录</h3>
            {excerpts.map((ex, idx) => (
              <details key={idx}>
                <summary>
                  <code>
                    {ex.path}{ex.start_line ? `:L${ex.start_line}` : ""}{ex.end_line ? `–L${ex.end_line}` : ""}
                  </code>
                </summary>
                {ex.text && <pre><code>{ex.text.slice(0, 1200)}</code></pre>}
              </details>
            ))}
          </section>
        )}

        <details className="cp-proj-research">
          <summary>如何在本机分析源码</summary>
          <p>在配对电脑上用 <code>interviewbuddy model setup</code> 配置模型。分析会把代码片段发给所选模型服务。</p>
          <p>在仓库目录运行以下命令，确认上传后再打开项目库查看结果。</p>
          <code>interviewbuddy research . --deep --push</code>
        </details>
      </div>
    </dialog>
  );
}

