import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { ExamReviewPane } from "../src/interview/exam/ExamReviewPane.tsx";
import { computeLineDiff } from "../src/interview/exam/CodeDiffView.tsx";
import { CodeEditor, inferCodeLanguage, appendCodeNote } from "../src/interview/exam/CodeEditor.tsx";
import { HoldToTalkButton } from "../src/interview/voice/HoldToTalkButton.tsx";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (typeof node === "object" && "children" in node && node.children) {
    return textOf(node.children);
  }
  return "";
}

test("computeLineDiff detects additions, deletions, and strips reference HTML", () => {
  const diff = computeLineDiff(
    "def allow(key):\n    return True",
    "<pre><code>def allow(key):\n    trim_window(key)\n    return True</code></pre>",
  );
  assert.ok(diff.some((l) => l.kind === "same" && l.text === "def allow(key):"));
  assert.ok(diff.some((l) => l.kind === "add" && l.text.includes("trim_window")));
});

test("ExamReviewPane separates UNKNOWN KPI, filters by skill_breakdown, and triggers per-question & per-rubric AI tutoring", async () => {
  const sampleReport = {
    id: 42,
    title: "Agent 并发限流专项考",
    status: "COMPLETED",
    kind: "focused",
    score: 50,
    total_points: 30,
    gained_points: 15,
    skill_breakdown: [
      {
        skill_key: "async-concurrency",
        skill_name: "异步并发与限流",
        q_count: 2,
        earned: 10,
        max: 20,
        ratio: 0.5,
        verdicts: { CORRECT: 1, PARTIAL: 1, WRONG: 0 },
        order_nos: [1, 2],
      },
      {
        skill_key: "rag-retrieval",
        skill_name: "RAG 检索",
        q_count: 1,
        earned: null,
        max: 10,
        ratio: null,
        verdicts: { CORRECT: 0, PARTIAL: 0, WRONG: 0 },
        order_nos: [3],
      },
    ],
    questions: [
      {
        order_no: 1,
        short_code: "Q-C1",
        title: "实现异步滑动窗口限流器",
        qtype: "code",
        answer_format: "code",
        options: null,
        skill: "异步并发与限流",
        skill_key: "async-concurrency",
        code_language: "python",
        reference_answer: "def allow():\n    prune()\n    return True",
        answer: {
          text_answer: "def allow():\n    return True",
          points: 4,
          max_points: 10,
          verdict: "PARTIAL",
          feedback: {
            missed_points: ["缺少过期时间戳裁剪"],
            criterion_scores: [
              {
                criterion_id: "c_prune",
                title: "时间窗口裁剪",
                score: 0,
                max_score: 5,
                answer_quotes: [],
                satisfied_anchors: [],
                missing_points: ["未移除过期条目"],
                reasoning_summary: "未清理窗口外时间戳",
                why_not_higher: "高并发下会内存泄漏",
              },
            ],
          },
        },
      },
      {
        order_no: 2,
        short_code: "Q-P2",
        title: "幂等键设计要点",
        qtype: "open",
        answer_format: "open",
        options: null,
        skill: "异步并发与限流",
        skill_key: "async-concurrency",
        reference_answer: "客户端生成唯一键 + 服务端唯一索引",
        answer: {
          text_answer: "客户端生成 UUID 并在数据库加唯一约束",
          points: 10,
          max_points: 10,
          verdict: "CORRECT",
          feedback: { hit_points: ["唯一约束"], missed_points: [] },
        },
      },
      {
        order_no: 3,
        short_code: "Q-U3",
        title: "RRF 融合公式说明",
        qtype: "open",
        answer_format: "open",
        options: null,
        skill: "RAG 检索",
        skill_key: "rag-retrieval",
        answer: {
          text_answer: "1/(k+rank)",
          points: null,
          max_points: 10,
          verdict: "UNKNOWN",
          feedback: {},
        },
      },
    ],
  };

  const asked = [];
  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        null,
        h(ExamReviewPane, {
          examId: 42,
          initialReport: sampleReport,
          compact: true,
          onAskQuestion: (payload) => asked.push(payload),
        }),
      ),
    );
  });

  // 1. UNKNOWN KPI card is separated honestly (1 UNKNOWN, 0 WRONG)
  const unknownCard = tree.root.findByProps({ "data-testid": "kpi-unknown-card" });
  assert.match(textOf(unknownCard.toJSON?.() ?? unknownCard), /1 \/ 3/);

  // 2. skill_breakdown renders and filters questions when clicked
  const breakdown = tree.root.findByProps({ "data-testid": "exam-skill-breakdown" });
  assert.ok(breakdown);
  const ragSkillBtn = breakdown
    .findAllByType("button")
    .find((b) => textOf(b).includes("RAG 检索"));
  assert.ok(ragSkillBtn);
  await act(async () => {
    ragSkillBtn.props.onClick();
  });
  assert.equal(tree.root.findAllByProps({ "data-testid": "review-question-card-1" }).length, 0);
  assert.equal(tree.root.findAllByProps({ "data-testid": "review-question-card-3" }).length, 1);

  // Clear skill filter
  await act(async () => {
    ragSkillBtn.props.onClick();
  });
  assert.equal(tree.root.findAllByProps({ "data-testid": "review-question-card-1" }).length, 1);

  // 3. Clicking PASS question deep-dive works!
  const askPassBtn = tree.root.findByProps({ "data-testid": "ask-question-btn-2" });
  await act(async () => {
    askPassBtn.props.onClick();
  });
  assert.equal(asked.length, 1);
  assert.equal(asked[0].examId, 42);
  assert.equal(asked[0].orderNo, 2);

  // 4. Expanding Q1 inline accordion renders CodeDiffView + per-rubric AI ask button
  const q1Card = tree.root.findByProps({ "data-testid": "review-question-card-1" });
  const toggleHead = q1Card.findByProps({ role: "button" });
  await act(async () => {
    toggleHead.props.onClick();
  });
  const diffView = tree.root.findByProps({ "data-testid": "exam-code-diff-view" });
  assert.ok(diffView);
  const rubricAsk = tree.root.findByProps({ "data-testid": "ask-rubric-1-c_prune" });
  await act(async () => {
    rubricAsk.props.onClick();
  });
  assert.equal(asked.length, 2);
  assert.equal(asked[1].rubricCriterion, "时间窗口裁剪");
});

test("spoken notes remain comments across line breaks and preserve the existing answer", () => {
  assert.equal(appendCodeNote("pass", "python", "思路\r\nprint(42)\rreturn"), "pass\n# 思路\n# print(42)\n# return\n");
  assert.equal(appendCodeNote("SELECT 1;\n", "sql", "O(n)\nSELECT 2;"), "SELECT 1;\n-- O(n)\n-- SELECT 2;\n");
  assert.equal(appendCodeNote("", "typescript", "first\u2028second"), "// first\n// second\n");
  assert.equal(appendCodeNote("answer", "plaintext", " \t "), "answer");
});

test("CodeEditor infers languages, inserts 4 spaces on Tab, resets template, and shows ADR-0007 badge", async () => {
  assert.equal(inferCodeLanguage("TypeScript"), "typescript");
  assert.equal(inferCodeLanguage(null, "func main() { ch := make(chan int) }"), "go");
  assert.equal(inferCodeLanguage(null, "SELECT id FROM exams GROUP BY id"), "sql");

  let code = "";
  let lang = "python";
  let tabCount = 0;
  let resetCount = 0;
  let tree;
  await act(async () => {
    tree = create(
      h(CodeEditor, {
        value: code,
        onChange: (next) => {
          code = next;
        },
        language: lang,
        onLanguageChange: (next) => {
          lang = next;
        },
        starterCode: "class Limiter:\n    pass\n",
        onTabUsed: () => {
          tabCount += 1;
        },
        onTemplateReset: () => {
          resetCount += 1;
        },
      }),
    );
  });

  const statusBar = tree.root.findByProps({ "data-testid": "ide-status-bar" });
  assert.match(textOf(statusBar), /评分时不运行代码|Grading does not run code/);
  assert.match(textOf(statusBar), /5 秒|5 seconds/);
  assert.match(textOf(statusBar), /仅运行可信代码|trusted code only/i);
  assert.doesNotMatch(textOf(statusBar), /NOT_EXECUTED|Rubric/);

  // Fallback textarea in Node test runner handles Tab = 4 spaces
  const ta = tree.root.findByType("textarea");
  await act(async () => {
    ta.props.onKeyDown({
      key: "Tab",
      preventDefault: () => {},
      currentTarget: { selectionStart: 0, selectionEnd: 0 },
    });
  });
  assert.equal(tabCount, 1);
  assert.equal(code, "    ");

  // Reset template restores starterCode
  const resetBtn = tree.root.findByProps({ "data-testid": "ide-reset-template-btn" });
  await act(async () => {
    resetBtn.props.onClick();
  });
  assert.equal(resetCount, 1);
  assert.equal(code, "class Limiter:\n    pass\n");
});

test("HoldToTalkButton renders accessible cloud ASR trigger", async () => {
  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        null,
        h(HoldToTalkButton, {
          onTranscript: () => {},
          variant: "bar",
        }),
      ),
    );
  });
  const btn = tree.root.findByProps({ "aria-label": "点击说，录音将上传至语音服务转写" });
  assert.ok(btn);
});
