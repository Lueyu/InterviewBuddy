import { useState } from "react";
import { api, type ExamHistoryPage, type ExamsData } from "../../api/client";
import {
  ButtonLink,
  chatLink,
  dateText,
  matches,
  PageTitle,
  QueryState,
  Row,
  Search,
  useAction,
  useRead,
} from "./ui";

type Attempt = ExamsData["history"][number] & { created_at?: string };
const examStatus: Record<string, string> = {
  CREATED: "待开始",
  ACTIVE: "进行中",
  SUBMITTED: "已交卷",
  TRANSCRIPT_CONFIRMED: "已确认答卷",
  SCORING: "评分中",
  COMPLETED: "已完成",
  ABORTED: "已结束",
  EXPIRED: "已到期",
  SCORING_FAILED: "评分失败",
  SCORING_RETRY_WAIT: "等待重试",
  NEEDS_REVIEW: "待复核",
  FROZEN: "已交卷",
};
const resumable = new Set(["CREATED", "ACTIVE"]);
const reportable = new Set([
  "COMPLETED",
  "SCORING",
  "FROZEN",
  "SCORING_FAILED",
  "SCORING_RETRY_WAIT",
  "NEEDS_REVIEW",
]);

export function History() {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [sort, setSort] = useState("recent");
  const [additional, setAdditional] = useState<ExamHistoryPage[]>([]);
  const source = useRead<ExamHistoryPage>("/exams/history");
  const action = useAction();
  const last = additional[additional.length - 1] ?? source.data;
  const rows: Attempt[] = [
    ...new Map(
      [source.data, ...additional]
        .flatMap((page) => page?.history ?? [])
        .map((row) => [row.id, row]),
    ).values(),
  ].filter((row) => (!status || row.status === status) && matches(query, row.title));
  if (sort === "score") rows.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));

  return (
    <>
      <PageTitle
        title="评测历史"
        intro={source.data ? `${source.data.total_count} 次正式考试与模拟记录` : undefined}
      />
      <section className="ial-panel">
        <div className="ial-toolbar">
          <Search value={query} onChange={setQuery} placeholder="搜索已加载记录" />
          <select
            aria-label="考试状态"
            value={status}
            onChange={(event) => setStatus(event.target.value)}
          >
            <option value="">全部状态</option>
            {Object.entries(examStatus).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="考试排序"
            value={sort}
            onChange={(event) => setSort(event.target.value)}
          >
            <option value="recent">从新到旧</option>
            <option value="score">已加载记录按得分</option>
          </select>
          <span className="ial-spacer" />
          <ButtonLink to="/exam" primary>
            去组卷考核
          </ButtonLink>
        </div>
        <QueryState
          {...source}
          retry={source.reload}
          empty={
            source.data && !rows.length
              ? last?.next_cursor
                ? "已加载的记录中没有匹配结果。"
                : "暂无符合条件的考试记录。"
              : undefined
          }
        />
        <ol className="ial-list">
          {rows.map((row) => {
            const isReportable = reportable.has(row.status);
            const isResumable = !isReportable && resumable.has(row.status);
            const rowHref = isReportable
              ? `/exam/${row.id}/report`
              : isResumable
                ? `/exam/${row.id}`
                : undefined;
            const rowActionLabel = isReportable
              ? "查看报告"
              : isResumable
                ? row.status === "CREATED"
                  ? "开始考试"
                  : "继续考试"
                : undefined;
            return (
              <Row
                icon="history"
                key={row.id}
                title={row.title}
                subtitle={[
                  dateText(row.completed_at ?? row.started_at ?? row.created_at),
                  examStatus[row.status] ?? row.status,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                status={
                  row.status === "COMPLETED" && row.score != null ? row.score + " 分" : "暂无分数"
                }
                href={rowHref}
                hrefActionLabel={rowActionLabel}
              />
            );
          })}
        </ol>
        <QueryState error={action.error} />
        {last?.next_cursor && (
          <div className="ial-footer">
            <button
              className="ial-button"
              disabled={action.busy}
              onClick={() =>
                void action.run(async () => {
                  const page = await api.get<ExamHistoryPage>(
                    `/exams/history?before_id=${last.next_cursor}`,
                  );
                  setAdditional((value) => [...value, page]);
                })
              }
            >
              加载更多
            </button>
          </div>
        )}
      </section>
    </>
  );
}

