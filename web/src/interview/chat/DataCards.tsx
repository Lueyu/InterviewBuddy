import { useState } from "react";
import { useLocale, useT } from "../../i18n";
import { Link } from "react-router-dom";
import { EvidenceGauge } from "../kit/EvidenceGauge";
import { HonestRadar } from "../kit/HonestRadar";
import { ReadCard } from "./ui";
import { chatUrl, questionSearch, type LibraryInventory } from "./model";

interface BenchmarkRow {
  skill: { key: string; name: string };
  target_level: number;
  current_level: number | null;
  weight_pct: number;
  status: string;
  evidence_coverage: number;
}
interface Benchmark {
  standard: { role: string; level: string; is_seed: boolean; note?: string } | null;
  rows: BenchmarkRow[];
}

function isTargetLevel(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 5;
}

function isCurrentLevel(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 5;
}

export function BenchmarkCard() {
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  return (
    <ReadCard<Benchmark>
      title="岗位能力快照"
      path="/benchmark"
      render={({ standard, rows }) => {
        if (!standard || !rows.length)
          return <p>当前暂无岗位标准。导入一份 JD 后，可以查看其要求和现有能力证据。</p>;
        const domains = rows.flatMap((row) => {
          if (!isTargetLevel(row.target_level)) return [];
          const evidence =
            typeof row.evidence_coverage === "number" &&
            Number.isFinite(row.evidence_coverage) &&
            row.evidence_coverage > 0
              ? Math.floor(row.evidence_coverage)
              : 0;
          const normalizedStatus = (row.status ?? "").trim().toUpperCase();
          const current =
            isCurrentLevel(row.current_level) && evidence > 0 && normalizedStatus !== "UNKNOWN"
              ? row.current_level
              : null;
          return [
            {
              key: row.skill.key,
              name: row.skill.name,
              current,
              target: row.target_level,
              status: normalizedStatus || "UNKNOWN",
              evidence,
            },
          ];
        });
        if (!domains.length)
          return <p>当前暂无岗位标准。导入一份 JD 后，可以查看其要求和现有能力证据。</p>;
        const radarDomains = domains.slice(0, 6);
        const measured = domains.filter((d) => d.current !== null);
        const gaps = measured.filter((d) => d.current! < d.target);
        const largest = [...gaps].sort(
          (a, b) => b.target - b.current! - (a.target - a.current!),
        )[0];
        const missing = domains.length - measured.length;
        const active = domains.find((d) => d.key === selectedKey) ?? largest ?? domains[0];
        return (
          <>
            <p>
              {largest
                ? "优先检查「" +
                  largest.name +
                  "」。它在已评估维度里与岗位目标差距最大，适合先用新题验证具体缺口。"
                : measured.length
                  ? "已测维度达到当前岗位目标，可以安排延迟复测，检查换一道题后是否仍能独立作答。"
                  : "目前缺少可比的独立作答证据。可以先做一次正式诊断，再判断应优先补哪项。"}
              {missing > 0 && " 还有 " + missing + " 个维度缺少证据。"}
            </p>
            <div className="ia-chat-metrics">
              {radarDomains.length >= 3 && (
                <HonestRadar
                  domains={radarDomains}
                  selectedKey={active?.key ?? null}
                  onSelectDomain={(d) => setSelectedKey(d.key)}
                />
              )}
              <EvidenceGauge
                domains={domains}
                size={136}
                selectedKey={active?.key ?? null}
                onSelectDomain={(d) => setSelectedKey(d.key)}
                subtitle="有独立证据"
                unknownLabel="证据不足 UNKNOWN"
              />
            </div>
            {active ? (
              <p className="ia-chat-drill-note cp-tabular" aria-live="polite">
                <strong>{active.name}</strong>：实测{" "}
                {active.current === null ? "UNKNOWN" : `L${active.current.toFixed(1)}`} / 目标 L
                {active.target.toFixed(1)} · {active.evidence} 份独立覆盖
              </p>
            ) : null}
            {radarDomains.length >= 3 && (
              <div className="ia-chat-chart-legend">
                <span>实测能力</span>
                <span>岗位要求</span>
              </div>
            )}
            <details>
              <summary>各维度与证据</summary>
              <p>
                证据覆盖仅统计具备独立作答记录的能力域；未测或证据不足的能力域保持 UNKNOWN，不折算为
                0。
              </p>
              <ul className="ia-chat-data-list">
                {domains.map((domain) => (
                  <li
                    key={domain.key}
                    className={`is-clickable${active?.key === domain.key ? " is-selected" : ""}`}
                    role="button"
                    tabIndex={0}
                    onClick={() => setSelectedKey(domain.key)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        setSelectedKey(domain.key);
                      }
                    }}
                  >
                    <strong>{domain.name}</strong>
                    <span>
                      实测 {domain.current === null ? "UNKNOWN" : `L${domain.current.toFixed(1)}`} /
                      目标 L{domain.target.toFixed(1)} · {domain.evidence} 份覆盖
                    </span>
                  </li>
                ))}
              </ul>
            </details>
            <div className="ia-chat-card-foot">
              <small>
                {standard.role} ·{" "}
                {standard.note || (standard.is_seed ? "种子标准" : standard.level)}
              </small>
              <Link to="/twin">查看数字分身 →</Link>
            </div>
          </>
        );
      }}
    />
  );
}

interface PlanItem {
  key: string;
  title: string;
  minutes: number;
  criteria: string;
  stage?: string;
  source: string;
  task_id: number | null;
  question_id?: number | null;
  study_session_id?: number | null;
  status: string;
}

interface Plan {
  today: string;
  days: { date: string; items: PlanItem[] }[];
}

function planSource(item: PlanItem, english: boolean) {
  if (item.task_id != null) {
    if (item.source === "retest") return english ? "Saved task · Retest" : "已保存任务 · 复测";
    return english ? "Saved task" : "已保存任务";
  }
  switch (item.source) {
    case "curriculum": return english ? "Suggested lesson" : "推荐课程";
    case "sprint": return english ? "Sprint" : "冲刺计划";
    case "goal": return english ? "Learning goal" : "学习目标";
    case "question": return english ? "Practice question" : "习题练习";
    default: return english ? "Study activity" : "学习安排";
  }
}

export function PlanCard({ practice, sessionId }: {
  practice: (title: string, questionId?: number) => void;
  sessionId?: number;
}) {
  const english = useLocale() === "en";
  return (
    <ReadCard<Plan>
      title={english ? "Daily study plan" : "每日学习计划"}
      path="/learning/daily-plan"
      render={(plan) => {
        const day = plan.days.find((item) => item.date === plan.today);
        const next = plan.days.find(
          (item) =>
            item.date > plan.today && item.items.some((task) => task.status !== "completed"),
        );
        if (!day?.items.length)
          return (
            <p>
              {next ? (
                  english ? `Nothing scheduled today. Your next session is on ${next.date}.` : `今天没有排定的练习。下次安排在 ${next.date}。`
              ) : (
                english ? "No practice scheduled. Try an exercise or an exam to plan your next steps." : "目前没有排定练习。可以先做一次练习或独立考试，再依据结果安排后续学习。"
              )}
            </p>
          );
        const saved = day.items.filter((item) => item.task_id != null).length;
        return (
          <>
            <p>
              {plan.today} · {english
                ? `${saved} saved ${saved === 1 ? "task" : "tasks"}`
                : `已保存任务 ${saved} 项`}
            </p>
            <ul className="ia-chat-data-list ia-chat-plan-items">
              {day.items.map((item) => {
                const canOpenSession = Boolean(item.study_session_id && item.study_session_id !== sessionId);
                const canPractice = !item.study_session_id && item.status !== "completed";
                const clickable = canOpenSession || canPractice;
                return (
                  <li
                    key={item.key}
                    className={clickable ? "is-clickable" : undefined}
                    onClick={
                      canPractice
                        ? () => practice(item.title, item.question_id ?? undefined)
                        : canOpenSession
                          ? (event) => {
                              if ((event?.target as HTMLElement | null)?.closest?.("a, button")) return;
                              event?.currentTarget?.querySelector?.<HTMLElement>("a")?.click?.();
                            }
                          : undefined
                    }
                  >
                    <div>
                      <strong>{item.title}</strong>
                      <small>
                      {planSource(item, english)} ·{" "}
                        {item.study_session_id && item.stage ? item.stage + " · " : ""}
                        {item.minutes}{english ? " min" : " 分钟"}
                        {item.status === "completed" && (english ? " · Completed" : " · 已完成")}
                        {item.study_session_id && item.study_session_id === sessionId
                          ? (english ? " · This conversation" : " · 当前对话")
                          : ""}
                      </small>
                    </div>
                    {item.criteria && item.criteria.trim() !== item.title.trim() && <p>{item.criteria}</p>}
                    {item.study_session_id ? (
                      item.study_session_id !== sessionId && (
                        <Link
                          to={chatUrl(item.study_session_id)}
                          onClick={(event) => event?.stopPropagation?.()}
                        >
                          {english ? "Continue conversation" : "继续对应对话"}
                        </Link>
                      )
                    ) : (
                      item.status !== "completed" && (
                        <button
                          onClick={(event) => {
                            event?.stopPropagation?.();
                            practice(item.title, item.question_id ?? undefined);
                          }}
                        >
                          {english ? "Practice in chat" : "在聊天内练习"}
                        </button>
                      )
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        );
      }}
    />
  );
}

export function LibraryInventoryCard({
  inventory,
  select,
  disabled,
}: {
  inventory: LibraryInventory;
  select: (title: string, id: number) => void;
  disabled: boolean;
}) {
  const [page, setPage] = useState(0);
  const { items, total } = inventory;
  const english = useLocale() === "en";
  const pageSize = 10;
  const start = page * pageSize;
  const end = Math.min(start + pageSize, items.length);
  return (
    <section
      className="ia-chat-output"
      aria-label={english ? "Question bank results" : "题库检索结果"}
    >
      {items.length > 0 && (
        <>
          <ol className="ia-chat-data-list" start={start + 1}>
            {items.slice(start, end).map((row, index) => (
              <li
                key={row.id}
                className={disabled ? undefined : "is-clickable"}
                onClick={() => {
                  if (!disabled) select(row.title, row.id);
                }}
              >
                <div>
                  <strong>
                    {start + index + 1}. {row.title}
                  </strong>
                  <small>
                    {[row.difficulty + " / 5", row.topic, ...row.tags].filter(Boolean).join(" · ")}
                  </small>
                </div>
                <button
                  disabled={disabled}
                  aria-label={(english ? "Answer in chat: " : "在聊天内作答：") + row.title}
                  onClick={(event) => {
                    event?.stopPropagation?.();
                    select(row.title, row.id);
                  }}
                >
                  {english ? "Answer in chat" : "在聊天内作答"}
                </button>
              </li>
            ))}
          </ol>
          {items.length > pageSize && (
            <div className="ia-chat-actions" aria-label={english ? "Results pages" : "结果分页"}>
              <button disabled={start === 0} onClick={() => setPage(page - 1)}>
                {english ? "Previous" : "上一页"}
              </button>
              <span aria-live="polite">
                {english
                  ? `${start + 1}–${end} of ${total}`
                  : `第 ${start + 1}–${end} 道，共 ${total} 道`}
              </span>
              <button disabled={end === items.length} onClick={() => setPage(page + 1)}>
                {english ? "Next" : "下一页"}
              </button>
            </div>
          )}
        </>
      )}
      {(items.length === 0 || items.length < total) && (
        <Link to="/library/questions">{english ? "Open the question bank" : "打开资料库题库"}</Link>
      )}
    </section>
  );
}

interface BankSearch {
  total: number;
  items: { id: number; title: string; short_code: string; skill?: string; source_type: string }[];
}

export function QuestionSearchCard({
  content,
  select,
}: {
  content: string;
  select: (title: string, id: number) => void;
}) {
  const t = useT();
  const [input, setInput] = useState(questionSearch(content));
  const [query, setQuery] = useState(input);
  const limit = Math.min(
    12,
    Math.max(1, Number(/(?:抽|找|挑)\s*(\d+)\s*道/.exec(content)?.[1] ?? 5)),
  );
  return (
    <section className="ia-chat-output">
      <form
        className="ia-chat-actions"
        onSubmit={(event) => {
          event.preventDefault();
          setQuery(input.trim());
        }}
      >
        <input
          aria-label={t("interview.search.keywords")}
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder={t("interview.search.placeholder")}
        />
        <button>{t("interview.search.submit")}</button>
      </form>
      <ReadCard<BankSearch>
        title={t("interview.search.title")}
        path={"/bank?" + new URLSearchParams({ q: query, limit: String(limit) })}
        render={(data) => (
          <>
            <p>
              {data.total
                ? t("interview.search.matches", { count: data.total })
                : t("interview.search.empty")}
            </p>
            <ul className="ia-chat-data-list">
              {data.items.map((row) => (
                <li
                  key={row.id}
                  className="is-clickable"
                  onClick={() => select(row.title, row.id)}
                >
                  <div>
                    <strong>{row.title}</strong>
                    <small>
                      {row.short_code}
                      {row.skill ? " · " + row.skill : ""}
                    </small>
                  </div>
                  <button
                    onClick={(event) => {
                      event?.stopPropagation?.();
                      select(row.title, row.id);
                    }}
                  >
                    {t("interview.search.answer")}
                  </button>
                </li>
              ))}
            </ul>
            <Link to="/library/questions">{t("interview.search.open")}</Link>
          </>
        )}
      />
    </section>
  );
}

interface ExamHistory {
  history: {
    id: number;
    title: string;
    status: string;
    score: number | null;
    created_at: string;
  }[];
}
export function HistoryCard({ sessionId }: { sessionId?: number }) {
  return (
    <ReadCard<ExamHistory>
      title="最近考试记录"
      path="/exams/history"
      render={({ history }) => {
        if (!history.length)
          return <p>当前还没有考试记录。正式提交后，可以在这里查看结果与逐题反馈。</p>;
        const scored = history
          .filter((item) => item.score !== null && item.status === "COMPLETED")
          .slice(0, 8)
          .reverse();
        const height = 100;
        const points = scored.map((item, index) => {
          const x = 18 + (scored.length === 1 ? 132 : (264 * index) / (scored.length - 1));
          const y = 12 + (Math.min(100, Math.max(0, 100 - (item.score ?? 0))) * height) / 100;
          return { x, y, item };
        });
        return (
          <>
            <p>
              {scored.length >= 2
                ? "折线按考试发生顺序显示已评分记录。考试的范围和难度可能不同，分数变化需要结合报告理解。"
                : "已评分记录还不足以判断趋势。可以打开单次报告，核对哪些题丢分以及原因。"}
            </p>
            {points.length > 0 && (
              <svg
                className="ia-chat-trend"
                viewBox="0 0 300 125"
                role="img"
                aria-label="近期考试分数"
              >
                {[12, 62, 112].map((y) => (
                  <line key={y} x1="18" x2="282" y1={y} y2={y} className="ia-chat-gridline" />
                ))}
                <polyline
                  points={points.map(({ x, y }) => x + "," + y).join(" ")}
                  className="ia-chat-trend-line"
                />
                {points.map(({ x, y, item }) => (
                  <circle key={item.id} cx={x} cy={y} r="4" className="ia-chat-point">
                    <title>
                      {item.title} {item.score} 分
                    </title>
                  </circle>
                ))}
              </svg>
            )}
            <ul className="ia-chat-data-list">
              {history.slice(0, 5).map((item) => {
                const canOpen = [
                  "COMPLETED",
                  "SCORING",
                  "SCORING_FAILED",
                  "NEEDS_REVIEW",
                  "FROZEN",
                  "SCORING_RETRY_WAIT",
                ].includes(item.status);
                return (
                  <li
                    key={item.id}
                    className={canOpen ? "is-clickable" : undefined}
                    onClick={
                      canOpen
                        ? (event) => {
                            if ((event?.target as HTMLElement | null)?.closest?.("a, button")) return;
                            event?.currentTarget?.querySelector?.<HTMLElement>("a")?.click?.();
                          }
                        : undefined
                    }
                  >
                    <div>
                      <strong>{item.title}</strong>
                      <small>
                        {item.created_at.slice(0, 10)}
                        {item.score !== null ? " · " + item.score + " 分" : ""}
                      </small>
                    </div>
                    {canOpen && (
                      <Link
                        to={chatUrl(sessionId, item.id)}
                        onClick={(event) => event?.stopPropagation?.()}
                      >
                        在聊天查看结果
                      </Link>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        );
      }}
    />
  );
}

interface ExamReport {
  title: string;
  status: string;
  score?: number | null;
  gained_points?: number | null;
  total_points?: number | null;
  overall?: { conclusion?: string } | null;
  questions?: {
    title: string;
    order_no: number;
    skill?: string;
    answer?: { points?: number; max_points?: number; verdict?: string } | null;
  }[];
}
const reportStates: Record<string, string> = {
  SCORING: "正在评分。评分完成后重新读取即可查看逐题结果。",
  SCORING_RETRY_WAIT: "评分暂时中断，系统正在等待重试。",
  SCORING_FAILED: "评分失败，目前没有可确认的考试成绩。",
  NEEDS_REVIEW: "评分需要复核，复核前暂无确认成绩。",
  FROZEN: "这份报告已冻结，暂无可用成绩。",
};

export function ReportCard({ id, close }: { id: number; close: () => void }) {
  return (
    <div className="ia-chat-output">
      <p>考试结果取自本次提交的正式报告。可以先看失分最多的题，再打开逐题解释核对依据。</p>
      <ReadCard<ExamReport>
        path={"/exams/" + id + "/report"}
        title="考试结果"
        render={(report) => {
          const open = "/exam/" + id + "/report";
          const low = report.questions?.filter(
            (row) =>
              row.answer?.points != null &&
              row.answer.max_points != null &&
              row.answer.points < row.answer.max_points,
          );
          return (
            <>
              <h4>{report.title}</h4>
              {report.status !== "COMPLETED" ? (
                <p>{reportStates[report.status] ?? "报告尚未完成评分。"}</p>
              ) : (
                <>
                  {report.score != null && (
                    <p className="ia-chat-report-score">
                      <strong>{report.score}</strong> 分
                      {report.gained_points != null && report.total_points != null && (
                        <small>
                          {" "}
                          · {report.gained_points}/{report.total_points} 原始分
                        </small>
                      )}
                    </p>
                  )}
                  <p>
                    {report.overall?.conclusion ||
                      (low?.length
                        ? "有 " +
                          low.length +
                          " 道题仍有失分。建议先从「" +
                          low[0].title +
                          "」的评分项查找漏答或不清楚的地方。"
                        : "报告已存档。打开逐题报告可核对作答及各评分项。")}
                  </p>
                </>
              )}
              <div className="ia-chat-actions">
                <Link to={open}>查看逐题报告 →</Link>
                <button onClick={close}>收起结果</button>
              </div>
            </>
          );
        }}
      />
    </div>
  );
}

interface ProjectList {
  items: { id: number; name: string; description?: string }[];
}
export function ProjectCard({ choose }: { choose: (id: number, title: string) => void }) {
  return (
    <ReadCard<ProjectList>
      path="/projects"
      title="选择已有项目"
      render={({ items }) => (
        <>
          <p>
            {items.length
              ? "选一个已有项目后，可以依据项目记录梳理 STAR 话术。缺失的职责、结果或数字需要你确认。"
              : "资料库还没有项目。可以在聊天里描述一次项目经历，先梳理你亲自做过的部分。"}
          </p>
          <ul className="ia-chat-data-list">
            {items.slice(0, 8).map((item) => (
              <li
                key={item.id}
                className="is-clickable"
                onClick={() => choose(item.id, item.name)}
              >
                <strong>{item.name}</strong>
                <button
                  onClick={(event) => {
                    event?.stopPropagation?.();
                    choose(item.id, item.name);
                  }}
                >
                  以此项目继续
                </button>
              </li>
            ))}
          </ul>
          <Link to="/library/projects">打开项目资料</Link>
        </>
      )}
    />
  );
}
