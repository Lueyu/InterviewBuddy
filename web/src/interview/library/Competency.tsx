import { useState } from "react";
import { api, getWorkspace, type BenchmarkData, type ExamHistoryPage } from "../../api/client";
import { EvidenceGauge } from "../kit/EvidenceGauge";
import { HonestRadar } from "../kit/HonestRadar";
import { useIsMobile } from "../mobile/useMobileViewport";
import { Icon as KitIcon } from "../kit/Icon";
import {
  ButtonLink,
  chatLink,
  chatPromptLink,
  dateText,
  examLink,
  PageTitle,
  PanelTitle,
  QueryState,
  type Items,
  useAction,
  useRead,
} from "./ui";
import { ExamTrend, percent, scoreTimeline, type Domain } from "./charts";
import StudyPlanCalendarBoard from "./StudyPlanCalendarBoard";

type Standard = BenchmarkData["standard"];
type BenchmarkRow = Omit<BenchmarkData["rows"][number], "skill_key" | "skill"> & {
  skill: { key: string; name: string };
};

export type TargetJdSkillHit =
  | string
  | {
      skill_key?: string | null;
      skill_name?: string | null;
      hits?: number | null;
    };

export function normalizeJdSkillPill(raw: unknown): string {
  if (typeof raw === "string") return raw.trim();
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    const name = typeof obj.skill_name === "string" ? obj.skill_name.trim() : "";
    if (name) return name;
    const key = typeof obj.skill_key === "string" ? obj.skill_key.trim() : "";
    if (key) return key;
    const label = typeof obj.name === "string" ? obj.name.trim() : typeof obj.label === "string" ? obj.label.trim() : "";
    if (label) return label;
  }
  return "";
}

export type TargetJdInfo = {
  id: number | null;
  origin: "ai_synthesized" | "user_saved" | string;
  title: string;
  company?: string | null;
  role?: string | null;
  level?: string | null;
  summary?: string | null;
  requirements?: Array<string | Record<string, unknown>>;
  keywords?: Array<string | Record<string, unknown>>;
  skill_hits?: TargetJdSkillHit[];
  text?: string;
  status?: string;
  synthesized_from?: {
    projects_count?: number;
    memories_count?: number;
    target_role?: string;
  };
  created_at?: string | null;
};

type Benchmark = {
  standard: Standard | null;
  rows: BenchmarkRow[];
  target_jd?: TargetJdInfo | null;
};

type Job = {
  id: number;
  title: string;
  company?: string | null;
  role?: string | null;
  status: string;
  created_at?: string | null;
};

type JobsResponse = Items<Job> & {
  target_jd?: TargetJdInfo | null;
};

type SavedJob = { title: string; applied: { version: string | null } };

function isTargetLevel(value: number | null): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 5;
}

function isCurrentLevel(value: number | null): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 5;
}

function formatLevelGap(diff: number): string {
  const abs = Math.abs(diff);
  return abs < 0.05 ? abs.toFixed(2) : abs.toFixed(1);
}

function JobForm({
  standard,
  latest,
  targetJd,
  onClose,
  onSaved,
}: {
  standard?: Standard | null;
  latest?: Job;
  targetJd?: TargetJdInfo | null;
  onClose: () => void;
  onSaved: (job: SavedJob) => void;
}) {
  const [title, setTitle] = useState(latest?.title ?? targetJd?.title ?? "");
  const [role, setRole] = useState(latest?.role || targetJd?.role || standard?.role || "");
  const [company, setCompany] = useState(latest?.company ?? targetJd?.company ?? "");
  const [body, setBody] = useState(targetJd?.text ?? "");
  const action = useAction();
  return (
    <form
      className="ial-form ial-inset"
      data-testid="target-jd-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!title.trim() || body.trim().length < 30) return;
        void action.run(async () => {
          const result = await api.post<SavedJob>("/benchmark/jd", {
            title: title.trim(),
            role: role.trim() || undefined,
            company: company.trim() || undefined,
            text: body.trim(),
            apply: true,
          });
          onSaved(result);
        });
      }}
    >
      <h3>{latest || targetJd ? "微调或替换目标岗位 JD" : "设置目标岗位"}</h3>
      <div className="ial-fields">
        <label>
          JD 标题
          <input
            aria-label="JD 标题"
            value={title}
            required
            maxLength={120}
            onChange={(event) => setTitle(event.target.value)}
          />
        </label>
        <label>
          岗位名称
          <input
            aria-label="岗位名称"
            value={role}
            maxLength={120}
            onChange={(event) => setRole(event.target.value)}
          />
        </label>
        <label>
          公司（可选）
          <input
            aria-label="公司（可选）"
            value={company}
            maxLength={120}
            onChange={(event) => setCompany(event.target.value)}
          />
        </label>
      </div>
      <label>
        岗位描述
        <textarea
          aria-label="岗位描述"
          value={body}
          required
          minLength={30}
          maxLength={20000}
          rows={6}
          onChange={(event) => setBody(event.target.value)}
        />
      </label>
      <small>
        {targetJd?.origin === "rule_baseline" || targetJd?.origin === "ai_synthesized"
          ? "已为你预填基于目标岗位生成的默认基线 JD（未调用模型），可直接微调后保存，或整段替换为目标公司的真实 JD（至少 30 字）。"
          : latest
            ? "更新会基于粘贴的原文生成新版岗位标准。请确认完整 JD（至少 30 字）。"
            : "粘贴至少 30 字岗位描述，用于更新岗位要求。"}
      </small>
      <QueryState error={action.error} />
      <div className="ial-actions">
        <button
          className="ial-button ial-primary"
          disabled={action.busy || !title.trim() || body.trim().length < 30}
        >
          保存并更新对标
        </button>
        <button type="button" className="ial-button" disabled={action.busy} onClick={onClose}>
          取消
        </button>
      </div>
    </form>
  );
}

function GapList({ domains }: { domains: Domain[] }) {
  if (!domains.length) return <QueryState empty="暂无岗位要求可比较。" />;
  return (
    <ul className="ial-gap-list">
      {domains.map((domain) => {
        const current = domain.current === null ? null : percent(domain.current);
        const target = percent(domain.target);
        const gap = current === null ? null : target - current;
        return (
          <li key={domain.key}>
            <span className="ial-gap-label">{domain.name}</span>
            <div
              className="ial-gap-track"
              role="img"
              aria-label={`${domain.name}，能力 ${current ?? "未知"}，岗位要求 ${target}，证据 ${domain.evidence} 条`}
            >
              {gap != null && (
                <span className="ial-gap-fill" style={{ width: Math.max(0, gap) + "%" }} />
              )}
            </div>
            <small>{gap == null ? "未评估" : gap <= 0 ? "已达标" : "差 " + gap + " 分"}</small>
          </li>
        );
      })}
    </ul>
  );
}

function WorkspaceCompetency() {
  const isMobile = useIsMobile();
  const [mobileJdExpanded, setMobileJdExpanded] = useState(false);
  const benchmark = useRead<Benchmark>("/benchmark");
  const jobs = useRead<JobsResponse>("/benchmark/jds");
  const history = useRead<ExamHistoryPage>("/exams/history");
  const [editing, setEditing] = useState(false);
  const [editingSkills, setEditingSkills] = useState(false);
  const [skillDraftText, setSkillDraftText] = useState("");
  const skillAction = useAction();
  const [saved, setSaved] = useState<SavedJob>();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const standard = benchmark.data?.standard;
  const latest = jobs.data?.items.find((job) => job.status === "APPLIED") ?? jobs.data?.items[0];
  const targetJd = benchmark.data?.target_jd ?? jobs.data?.target_jd ?? null;
  const isAiSynthesizedJd = targetJd?.origin === "rule_baseline" || targetJd?.origin === "ai_synthesized";

  const domains: Domain[] = standard
    ? (benchmark.data?.rows ?? []).flatMap((row) => {
        if (!isTargetLevel(row.target_level)) return [];
        const evidence =
          typeof row.evidence_coverage === "number" &&
          Number.isFinite(row.evidence_coverage) &&
          row.evidence_coverage > 0
            ? Math.floor(row.evidence_coverage)
            : 0;
        const weight =
          typeof row.weight_pct === "number" &&
          Number.isFinite(row.weight_pct) &&
          row.weight_pct >= 0
            ? row.weight_pct
            : 0;
        const normalizedStatus = (row.status ?? "").trim().toUpperCase();
        return [
          {
            key: row.skill.key,
            name: row.skill.name,
            target: row.target_level,
            weight,
            current:
              isCurrentLevel(row.current_level) && evidence > 0 && normalizedStatus !== "UNKNOWN"
                ? row.current_level
                : null,
            evidence,
            status: normalizedStatus || "UNKNOWN",
            next: row.next_step,
          },
        ];
      })
    : [];
  const measured = domains.filter((domain) => domain.current !== null).length;
  const passedDomains = domains.filter(
    (domain) => domain.current !== null && domain.current >= domain.target,
  );
  const gaps = domains
    .filter((domain) => domain.current !== null && domain.target > domain.current)
    .sort(
      (a, b) => (b.target - (b.current ?? 0)) * b.weight - (a.target - (a.current ?? 0)) * a.weight,
    );
  const unknownCount = domains.length - measured;
  const gapsSet = new Set(gaps.map((domain) => domain.key));
  const recommendations = [
    ...gaps,
    ...domains.filter((domain) => domain.status === "NEEDS_VALIDATION" && !gapsSet.has(domain.key)),
  ].slice(0, 3);
  const fallbackUnknown = domains.find((domain) => domain.current == null);
  const activeDomain =
    domains.find((d) => d.key === selectedKey) ?? gaps[0] ?? fallbackUnknown ?? domains[0];
  const points = scoreTimeline(history.data?.history ?? []);
  const savedActive = saved?.applied.version && saved.applied.version === standard?.version;

  const jdDomainPills = [
    ...new Set([
      ...(targetJd?.skill_hits ?? []).map((item) => normalizeJdSkillPill(item)),
      ...(targetJd?.keywords ?? []).map((item) => normalizeJdSkillPill(item)),
      ...domains.map((d) => String(d.name ?? "").trim()),
    ].filter(Boolean)),
  ].slice(0, 10);
  const jdRequirements = (targetJd?.requirements ?? [])
    .map((req) => (typeof req === "string" ? req.trim() : normalizeJdSkillPill(req)))
    .filter(Boolean);

  return (
    <div className="ial-page">
      <PageTitle
        title="能力对标"
        intro="基于目标岗位基线或真实 JD、动态日程看板与诚实能力雷达，精准闭环每一次备战。"
      />

      <section
        className={`ial-panel ial-job cp-target-jd-card${isAiSynthesizedJd ? " is-ai-synthesized" : ""}`}
        data-testid="target-jd-card"
      >
        <PanelTitle
          icon="projects"
          title={targetJd?.title || standard?.role || "目标岗位"}
          detail={
            isAiSynthesizedJd
              ? "默认岗位基线 JD"
              : targetJd?.origin === "user_saved"
                ? "已应用用户真实 JD"
                : standard?.is_seed
                  ? "种子岗位标准"
                  : standard
                    ? "已应用岗位标准"
                    : undefined
          }
        />

        {isAiSynthesizedJd && (
          <div className="cp-ai-jd-badge" data-testid="ai-synthesized-jd-badge">
            基于目标岗位与已有资料生成的默认对标基线（未调用模型）· 可随时编辑或粘贴真实 JD
          </div>
        )}

        <QueryState
          {...benchmark}
          retry={benchmark.reload}
          empty={benchmark.data && !standard && !targetJd ? "暂无岗位标准。" : undefined}
        />

        {targetJd ? (
          <div className="cp-target-jd-body">
            <div className="cp-target-jd-meta">
              {targetJd.role && <span className="cp-jd-role-pill">{targetJd.role}</span>}
              {targetJd.level && <span className="cp-jd-level-pill">{targetJd.level}</span>}
              {targetJd.company && <span className="cp-jd-company-pill">{targetJd.company}</span>}
              {targetJd.created_at && (
                <small className="cp-tabular">保存于 {dateText(targetJd.created_at)}</small>
              )}
              {isMobile && (
                <button
                  type="button"
                  className="cp-m-jd-collapse-btn"
                  data-testid="mobile-jd-collapse-toggle"
                  aria-expanded={mobileJdExpanded}
                  onClick={() => setMobileJdExpanded((open) => !open)}
                >
                  {mobileJdExpanded ? "收起 JD 详情 ▴" : "展开 JD 详情 ▾"}
                </button>
              )}
            </div>
            {(!isMobile || mobileJdExpanded) && (
              <>
                {targetJd.summary && <p className="cp-target-jd-summary">{targetJd.summary}</p>}
                {!!jdRequirements.length && (
                  <ul className="cp-target-jd-reqs">
                    {jdRequirements.slice(0, 4).map((req, idx) => (
                      <li key={idx}>{req}</li>
                    ))}
                  </ul>
                )}
              </>
            )}
            {jdDomainPills.length > 0 && (
              <div className="cp-pill-row" aria-label="目标能力域标签">
                {jdDomainPills.map((pill) => (
                  <span key={pill} className="cp-stack-pill">
                    {pill}
                  </span>
                ))}
              </div>
            )}
          </div>
        ) : (
          <>
            {standard && (
              <p>{[standard.level, standard.note, standard.version].filter(Boolean).join(" · ")}</p>
            )}
            {latest && (
              <p className="ial-muted">
                最近保存的 JD · {latest.title}
                {latest.company ? " · " + latest.company : ""}
                {latest.created_at ? " · " + dateText(latest.created_at) : ""}
              </p>
            )}
          </>
        )}

        {jobs.error && <QueryState error={"JD 记录读取失败。" + jobs.error} retry={jobs.reload} />}
        {saved && (
          <p role="status">
            {savedActive ? "已应用新版岗位标准。" : "JD 已保存。以当前显示的岗位标准版本为准。"}
          </p>
        )}

        <div className="ial-actions">
          {!editing && (
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="edit-target-jd-btn"
              onClick={() => setEditing(true)}
            >
              ✎ 微调 / 粘贴真实 JD
            </button>
          )}
          <ButtonLink to={chatPromptLink(`/jd ${targetJd?.role || standard?.role || ""}`)}>
            💬 用 /jd 校准
          </ButtonLink>
          {!editingSkills && (
            <button
              type="button"
              className="ial-button"
              onClick={() => {
                setSkillDraftText(domains.map((d) => d.name).join("，"));
                setEditingSkills(true);
              }}
            >
              编辑考察维度
            </button>
          )}
          <ButtonLink to={chatLink("prep", standard?.role || targetJd?.role || latest?.title)}>
            在聊天中制定备战计划
          </ButtonLink>
        </div>

        {editingSkills && (
          <form
            className="ial-form ial-inset"
            onSubmit={(event) => {
              event.preventDefault();
              const items = skillDraftText
                .split(/[,，\n;；]+/)
                .map((s) => s.trim())
                .filter(Boolean)
                .slice(0, 8);
              if (!items.length) return;
              void skillAction.run(async () => {
                await api.put("/benchmark/skills", { domains: items });
                setEditingSkills(false);
                benchmark.reload();
              });
            }}
          >
            <h3>自定义本工作区考察能力维度（1–8 项，逗号或换行分隔）</h3>
            <textarea
              rows={3}
              aria-label="自定义考察能力维度"
              value={skillDraftText}
              onChange={(e) => setSkillDraftText(e.target.value)}
              placeholder="例如：MECE 商业案例拆解，财务三表与估值建模，市场规模测算，高管汇报表达"
            />
            <QueryState error={skillAction.error} />
            <div className="ial-actions">
              <button className="ial-button ial-primary" disabled={skillAction.busy}>
                保存考察维度
              </button>
              <button
                type="button"
                className="ial-button"
                disabled={skillAction.busy}
                onClick={() => setEditingSkills(false)}
              >
                取消
              </button>
            </div>
          </form>
        )}

        {editing && (
          <JobForm
            standard={standard}
            latest={latest}
            targetJd={targetJd}
            onClose={() => setEditing(false)}
            onSaved={(value) => {
              setSaved(value);
              setEditing(false);
              benchmark.reload();
              jobs.reload();
            }}
          />
        )}
      </section>

      <StudyPlanCalendarBoard />

      <div className="cp-comp-hero-grid">
        <section className="ial-panel cp-comp-radar-panel">
          <PanelTitle
            icon="projects"
            title="诚实能力雷达 · 交互下钻"
            detail="仅依据独立作答证据，证据不足保持 UNKNOWN（绝不折算为 0）"
          />
          {domains.length ? (
            <div className="cp-comp-radar-body">
              <div className="cp-comp-radar-stage">
                <HonestRadar
                  domains={domains}
                  selectedKey={activeDomain?.key ?? null}
                  onSelectDomain={(domain) => setSelectedKey(domain.key)}
                />
                {domains.length >= 3 && (
                  <div className="cp-comp-legend cp-tabular">
                    <span>
                      <i className="cp-comp-dot-measured" aria-hidden="true" />
                      已测能力 ({measured})
                    </span>
                    <span>
                      <i className="cp-comp-dot-target" aria-hidden="true" />
                      岗位目标
                    </span>
                    <span>
                      <i className="cp-comp-dot-unknown" aria-hidden="true" />
                      UNKNOWN ({unknownCount})
                    </span>
                  </div>
                )}
              </div>
              {activeDomain ? (
                <div className="cp-comp-drilldown" aria-live="polite">
                  <div className="cp-comp-drill-head">
                    <strong>下钻 · {activeDomain.name}</strong>
                    <span
                      className={`cp-comp-pill cp-tabular ${
                        activeDomain.current === null
                          ? "is-unknown"
                          : activeDomain.current >= activeDomain.target
                            ? "is-pass"
                            : "is-gap"
                      }`}
                    >
                      {activeDomain.current === null
                        ? "证据不足 UNKNOWN"
                        : activeDomain.current >= activeDomain.target
                          ? "已达标"
                          : `缺口 -${formatLevelGap(activeDomain.target - activeDomain.current)}`}
                    </span>
                  </div>
                  <p className="cp-comp-drill-levels cp-tabular">
                    当前{" "}
                    <strong>
                      {activeDomain.current === null
                        ? "UNKNOWN"
                        : `L${activeDomain.current.toFixed(1)}`}
                    </strong>{" "}
                    · 目标 <strong>L{activeDomain.target.toFixed(1)}</strong> · 独立覆盖{" "}
                    <strong>{activeDomain.evidence}</strong> 题组
                  </p>
                  <p className="cp-comp-drill-note">
                    {activeDomain.next ||
                      (activeDomain.current === null
                        ? "该能力域尚无独立作答证据，建议先做一次同域限时首测。"
                        : activeDomain.current >= activeDomain.target
                          ? "已达当前岗位要求，可安排跨题独立复测巩固稳定性。"
                          : "建议先在聊天工作台拆解薄弱点，再抽同域新题独立验证。")}
                  </p>
                  <div className="ial-actions">
                    <ButtonLink to={chatLink("boost", activeDomain.name)} primary>
                      <KitIcon name="chat" size={14} />
                      在聊天中攻克此域
                    </ButtonLink>
                    <ButtonLink to={examLink(activeDomain.name)}>
                      <KitIcon name="target" size={14} />
                      {activeDomain.current === null ? "发起同域首测" : "同域新题复测"}
                    </ButtonLink>
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <QueryState empty="岗位要求和能力证据就绪后显示能力图。" />
          )}
        </section>

        <section className="ial-panel cp-comp-gauge-panel">
          <PanelTitle
            icon="chart"
            title="证据覆盖状态"
            detail={`${measured} / ${domains.length}`}
          />
          {domains.length ? (
            <div className="cp-comp-gauge-body">
              <EvidenceGauge
                domains={domains}
                selectedKey={activeDomain?.key ?? null}
                onSelectDomain={(domain) => setSelectedKey(domain.key)}
                subtitle="有独立证据"
                unknownLabel="证据不足 UNKNOWN"
              />
              <ul className="cp-comp-summary-rows">
                <li>
                  <span>已达标能力域</span>
                  <strong className="cp-tabular is-pass">
                    {passedDomains.length} / {domains.length}
                  </strong>
                </li>
                <li>
                  <span>待提升缺口域</span>
                  <strong className="cp-tabular is-gap">
                    {gaps.length} / {domains.length}
                  </strong>
                </li>
                <li>
                  <span>证据不足 UNKNOWN</span>
                  <strong className="cp-tabular is-unknown">
                    {unknownCount} / {domains.length}
                  </strong>
                </li>
              </ul>
              <p className="ial-muted">
                学习完成仅代表学过，需通过同域新题独立复测才更新能力等级。
              </p>
            </div>
          ) : (
            <QueryState empty="累积能力证据后显示覆盖分布。" />
          )}
        </section>
      </div>

      {domains.length > 0 && (
        <section className="ial-panel cp-comp-matrix-panel">
          <PanelTitle
            icon="projects"
            title="分域能力与行动矩阵"
            detail={`${domains.length} 项能力域`}
          />
          <div className="cp-comp-matrix-list">
            {domains.map((domain) => {
              const isSelected = activeDomain?.key === domain.key;
              const isUnknown = domain.current === null;
              const rawDiff = isUnknown ? null : domain.current! - domain.target;
              const isGap = rawDiff !== null && rawDiff < 0;
              const isSurplus = rawDiff !== null && rawDiff > 0;
              return (
                <div
                  key={domain.key}
                  className={`cp-comp-matrix-row${isSelected ? " is-selected" : ""}`}
                >
                  <button
                    type="button"
                    className="cp-comp-matrix-select"
                    aria-pressed={isSelected}
                    onClick={() => setSelectedKey(domain.key)}
                  >
                    <strong>{domain.name}</strong>
                    <span className="cp-tabular">
                      {isUnknown ? "UNKNOWN" : `L${domain.current!.toFixed(1)}`} / L
                      {domain.target.toFixed(1)}
                    </span>
                    <span className="cp-tabular">{domain.evidence} 题组</span>
                    <span
                      className={`cp-comp-pill cp-tabular ${
                        isUnknown ? "is-unknown" : isGap ? "is-gap" : "is-pass"
                      }`}
                    >
                      {isUnknown
                        ? "证据不足"
                        : isGap
                          ? `低于目标 -${formatLevelGap(rawDiff!)}`
                          : isSurplus
                            ? `超目标 +${formatLevelGap(rawDiff!)}`
                            : "已达标"}
                    </span>
                  </button>
                  <div className="cp-comp-matrix-cta">
                    <ButtonLink
                      to={
                        isUnknown
                          ? examLink(domain.name)
                          : isGap
                            ? chatLink("boost", domain.name)
                            : examLink(domain.name)
                      }
                      primary={isUnknown || isGap}
                    >
                      {isUnknown ? "发起首测" : isGap ? "带入聊天攻克" : "独立复测"}
                    </ButtonLink>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <div className="ial-bench-grid">
        <section className="ial-panel">
          <PanelTitle icon="chart" title="差距分布" detail="距离岗位要求" />
          <GapList domains={domains} />
          {gaps[0] && (
            <div className="ial-footer">
              <p>
                优先补齐「{gaps[0].name}」。能力 {percent(gaps[0].current ?? 0)} 分，要求{" "}
                {percent(gaps[0].target)} 分。
              </p>
              <ButtonLink to={examLink(gaps[0].name)}>打开专项练习</ButtonLink>
            </div>
          )}
        </section>
        <section className="ial-panel">
          <PanelTitle icon="chart" title="历史趋势" detail="最近完成的考试" />
          <QueryState
            {...history}
            retry={history.reload}
            empty={history.data && !points.length ? "暂无已完成且有分数的考试。" : undefined}
          />
          {!!points.length && (
            <>
              <ExamTrend points={points} />
              <p className="ial-muted">实线连接已完成的考试得分。不同试卷的分数可比性有限。</p>
            </>
          )}
          <p className="ial-muted">当前暂无同一岗位标准的历史匹配度数据。</p>
        </section>
        <section className="ial-panel">
          <PanelTitle icon="sparkles" title="下一步训练" />
          {recommendations.length ? (
            <ul className="ial-list">
              {recommendations.map((domain) => (
                <li className="ial-recommend" key={domain.key}>
                  <strong>{domain.name}</strong>
                  <p>{domain.next || "先复习相关知识，再用独立新题检验。"}</p>
                  <ButtonLink to={chatLink("boost", domain.name)}>在聊天中学习</ButtonLink>
                </li>
              ))}
            </ul>
          ) : fallbackUnknown ? (
            <div className="ial-recommend">
              <strong>先评估「{fallbackUnknown.name}」</strong>
              <p>这一领域还缺少可以用来估计水平的证据。</p>
              <ButtonLink to={examLink(fallbackUnknown.name)}>开始独立作答</ButtonLink>
            </div>
          ) : (
            <QueryState
              empty={measured ? "已有证据的维度暂未显示岗位差距。" : "累积能力证据后显示训练建议。"}
            />
          )}
        </section>
      </div>
    </div>
  );
}

export default function Competency() {
  return <WorkspaceCompetency key={getWorkspace()} />;
}
