import { MobileBottomSheet } from "../mobile/MobileBottomSheet";

export interface QuestionsMobileFilterSheetProps {
  open: boolean;
  onClose: () => void;
  topic: string;
  setTopic: (value: string) => void;
  topicOptions: string[];
  topicLabels: Map<string, string>;
  subTagFacets: Array<{ name: string; count: number }>;
  selectedTags: string[];
  toggleFilterTag: (name: string) => void;
  clearTags: () => void;
  difficulty: string;
  setDifficulty: (value: string) => void;
  sort: string;
  setSort: (value: string) => void;
  resetOffset: () => void;
  count: number | undefined;
  countScope: string;
}

export default function QuestionsMobileFilterSheet({
  open,
  onClose,
  topic,
  setTopic,
  topicOptions,
  topicLabels,
  subTagFacets,
  selectedTags,
  toggleFilterTag,
  clearTags,
  difficulty,
  setDifficulty,
  sort,
  setSort,
  resetOffset,
  count,
  countScope,
}: QuestionsMobileFilterSheetProps) {
  return (
    <MobileBottomSheet
      open={open}
      onClose={onClose}
      title="多维筛选与排序"
      testId="mobile-questions-filter-sheet"
      footer={
        <div className="cp-m-filter-sheet-foot">
          <button
            type="button"
            className="ial-button"
            onClick={() => {
              setTopic("");
              clearTags();
              setDifficulty("");
              setSort("default");
              resetOffset();
            }}
          >
            重置
          </button>
          <button type="button" className="ial-button ial-primary" onClick={onClose}>
            {count == null ? "查看结果" : `查看 ${count} 道匹配题目${countScope}`}
          </button>
        </div>
      }
    >
      <div className="cp-m-filter-group">
        <span className="cp-m-filter-group-label">知识点能力域</span>
        <div className="cp-m-filter-pills">
          <button
            type="button"
            aria-pressed={topic === ""}
            className={`cp-m-preset-pill${topic === "" ? " is-active" : ""}`}
            onClick={() => {
              setTopic("");
              resetOffset();
            }}
          >
            全部知识点
          </button>
          {topicOptions.map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={topic === value}
              className={`cp-m-preset-pill${topic === value ? " is-active" : ""}`}
              onClick={() => {
                setTopic(value);
                resetOffset();
              }}
            >
              {topicLabels.get(value) ?? value}
            </button>
          ))}
        </div>
      </div>

      {subTagFacets.length > 0 && (
        <div className="cp-m-filter-group">
          <span className="cp-m-filter-group-label">专题子标签（可多选）</span>
          <div className="cp-m-filter-pills">
            {subTagFacets.slice(0, 24).map((facet) => {
              const active = selectedTags.includes(facet.name);
              return (
                <button
                  key={facet.name}
                  type="button"
                  aria-pressed={active}
                  className={`cp-m-preset-pill${active ? " is-active" : ""}`}
                  onClick={() => toggleFilterTag(facet.name)}
                >
                  {facet.name} · {facet.count}
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="cp-m-filter-group">
        <span className="cp-m-filter-group-label">难度分级</span>
        <div className="cp-m-filter-pills">
          <button
            type="button"
            aria-pressed={difficulty === ""}
            className={`cp-m-preset-pill${difficulty === "" ? " is-active" : ""}`}
            onClick={() => {
              setDifficulty("");
              resetOffset();
            }}
          >
            不限难度
          </button>
          {[1, 2, 3, 4, 5].map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={difficulty === String(value)}
              className={`cp-m-preset-pill cp-tabular${difficulty === String(value) ? " is-active" : ""}`}
              onClick={() => {
                setDifficulty(String(value));
                resetOffset();
              }}
            >
              {`L${value}`}
            </button>
          ))}
        </div>
      </div>

      <div className="cp-m-filter-group">
        <span className="cp-m-filter-group-label">排序方式</span>
        <div className="cp-m-filter-pills">
          {(
            [
              { id: "default", label: "默认排序" },
              { id: "new", label: "最新加入" },
              { id: "difficulty", label: "难度从高到低" },
            ] as const
          ).map((opt) => (
            <button
              key={opt.id}
              type="button"
              aria-pressed={sort === opt.id}
              className={`cp-m-preset-pill${sort === opt.id ? " is-active" : ""}`}
              onClick={() => {
                setSort(opt.id);
                resetOffset();
              }}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>
    </MobileBottomSheet>
  );
}
