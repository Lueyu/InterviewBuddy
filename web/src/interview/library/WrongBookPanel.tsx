import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { BankData } from "../../api/client";
import { questionCaption } from "../exam/examState";
import { ButtonLink, dateText, examLink, QueryState, Search, useRead } from "./ui";

export interface WrongBookMistakeMeta {
  verdict: "WRONG" | "PARTIAL" | string;
  resolution_status: "unresolved" | "resolved" | string;
  points?: number | null;
  max_points?: number | null;
  gap_summary?: string | null;
  exam_id?: number | null;
  exam_title?: string | null;
  exam_kind?: string | null;
  order_no?: number | null;
  attempted_at?: string | null;
  wrong_attempts?: number;
}

export type WrongBookItem = BankData["items"][number] & {
  mistake?: WrongBookMistakeMeta | null;
};

export interface WrongBookPayload {
  total: number;
  wrong_counts?: {
    unresolved: number;
    resolved: number;
    all: number;
  };
  items: WrongBookItem[];
  facets?: {
    skills?: Array<{ key: string; name: string; count: number }>;
    topics?: Array<{ name: string; count: number }>;
  };
}

type WrongFilterStatus = "unresolved" | "resolved";

function verdictPresentation(mistake?: WrongBookMistakeMeta | null): {
  label: string;
  tone: "seal" | "amber" | "pass";
} {
  if (mistake?.resolution_status === "resolved") {
    return { label: "复测已通过", tone: "pass" };
  }
  if (mistake?.verdict === "PARTIAL") {
    return { label: "部分得分", tone: "amber" };
  }
  return { label: "未通过", tone: "seal" };
}

function examKindLabel(kind?: string | null, title?: string | null): string {
  if (title && title.trim()) return title.trim();
  if (kind === "diagnosis") return "独立诊断";
  if (kind === "focused") return "专项考试";
  if (kind === "bank") return "面经考试";
  if (kind === "project") return "项目面试";
  return "严肃测评";
}

export default function WrongBookPanel({
  onCountsLoaded,
}: {
  onCountsLoaded?: (counts: { unresolved: number; resolved: number }) => void;
}) {
  const [status, setStatus] = useState<WrongFilterStatus>("unresolved");
  const [skillKey, setSkillKey] = useState("");
  const [query, setQuery] = useState("");

  const endpoint = useMemo(() => {
    const params = new URLSearchParams({
      scope: "wrong",
      wrong_status: status,
      limit: "60",
    });
    if (skillKey) params.set("skill", skillKey);
    if (query.trim()) params.set("q", query.trim());
    return `/bank?${params.toString()}`;
  }, [status, skillKey, query]);

  const resource = useRead<WrongBookPayload>(endpoint);
  const data = resource.data;
  const unresolvedCount = data?.wrong_counts?.unresolved ?? 0;
  const resolvedCount = data?.wrong_counts?.resolved ?? 0;
  const items = data?.items ?? [];
  const skills = data?.facets?.skills ?? [];

  useEffect(() => {
    if (data?.wrong_counts && onCountsLoaded) {
      onCountsLoaded({
        unresolved: data.wrong_counts.unresolved,
        resolved: data.wrong_counts.resolved,
      });
    }
  }, [data?.wrong_counts, onCountsLoaded]);

  return (
    <div className="cp-wb-root" data-testid="wrong-book-panel">
      <div className="cp-wb-toolbar">
        <div className="cp-wb-filters" role="group" aria-label="错题状态筛选">
          <button
            type="button"
            data-testid="wrong-book-filter-unresolved"
            aria-pressed={status === "unresolved"}
            className={`cp-wb-filter-pill is-seal${status === "unresolved" ? " is-active" : ""}`}
            onClick={() => setStatus("unresolved")}
          >
            <span>未攻克</span>
            <span className="cp-tabular">{unresolvedCount}</span>
          </button>
          <button
            type="button"
            data-testid="wrong-book-filter-resolved"
            aria-pressed={status === "resolved"}
            className={`cp-wb-filter-pill${status === "resolved" ? " is-active" : ""}`}
            onClick={() => setStatus("resolved")}
          >
            <span>复测已通过</span>
            <span className="cp-tabular">{resolvedCount}</span>
          </button>
          <select
            aria-label="按能力域筛选错题"
            className="cp-wb-skill-select"
            value={skillKey}
            onChange={(event) => setSkillKey(event.target.value)}
          >
            <option value="">全部能力域</option>
            {skills.map((sk) => (
              <option key={sk.key} value={sk.key}>
                {`${sk.name} (${sk.count})`}
              </option>
            ))}
          </select>
        </div>
        <div className="cp-wb-search">
          <Search value={query} onChange={setQuery} placeholder="搜索错题或失分点…" />
        </div>
      </div>

      <section className="ial-panel cp-wb-table-panel">
        <QueryState
          {...resource}
          retry={resource.reload}
          empty={
            data && items.length === 0
              ? status === "unresolved"
                ? "当前没有待攻克的错题。完成独立诊断或专项考试后，未通过与部分得分题会自动汇集到这里。"
                : "暂无已通过复测的历史错题。"
              : undefined
          }
        />

        {data && items.length === 0 && status === "unresolved" ? (
          <div className="cp-wb-empty-cta">
            <ButtonLink to="/exam?new=1" primary>
              去发起一次专项测评 →
            </ButtonLink>
          </div>
        ) : null}

        {items.length > 0 ? (
          <ol className="cp-wb-list" data-testid="wrong-book-list">
            {items.map((item, idx) => {
              const mistake = item.mistake;
              const verdict = verdictPresentation(mistake);
              const examId = mistake?.exam_id;
              const metaParts = [
                mistake?.attempted_at ? dateText(mistake.attempted_at) : null,
                examKindLabel(mistake?.exam_kind, mistake?.exam_title),
                mistake && mistake.wrong_attempts && mistake.wrong_attempts > 1
                  ? `累计失分 ${mistake.wrong_attempts} 次`
                  : null,
              ].filter(Boolean);
              const retestUrl = examLink(item.topic || "");
              return (
                <li
                  key={`${item.id}-${examId ?? idx}`}
                  className="cp-wb-row"
                  data-testid={`wrong-book-row-${item.short_code}`}
                >
                  <span className="cp-wb-index cp-tabular" aria-hidden="true">
                    {String(idx + 1).padStart(2, "0")}
                  </span>
                  <div className="cp-wb-body">
                    <h3 className="cp-wb-title">{questionCaption(item.title)}</h3>
                    <p className="cp-wb-gap">
                      {mistake?.gap_summary
                        ? `评委缺口：${mistake.gap_summary}`
                        : "可在原卷战报查看逐条评分解析与参考思路。"}
                    </p>
                    <div className="cp-wb-meta">
                      <span className={`cp-wb-badge is-${verdict.tone}`}>{verdict.label}</span>
                      {item.skill ? (
                        <span className="cp-wb-badge is-accent">{item.skill}</span>
                      ) : item.topic ? (
                        <span className="cp-wb-badge is-accent">{item.topic}</span>
                      ) : null}
                      {metaParts.length > 0 ? (
                        <span className="cp-wb-meta-text">{metaParts.join(" · ")}</span>
                      ) : null}
                    </div>
                  </div>
                  <div className="cp-wb-actions">
                    <Link to={retestUrl} className="cp-wb-retest-btn">
                      针对复测 →
                    </Link>
                    {examId ? (
                      <Link
                        to={`/exam/${examId}/report`}
                        className="cp-wb-report-link"
                        data-testid={`wrong-book-report-${examId}`}
                      >
                        查看原卷战报
                      </Link>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ol>
        ) : null}
      </section>
    </div>
  );
}
