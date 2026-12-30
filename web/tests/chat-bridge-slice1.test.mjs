import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { api, ApiError } from "../src/api/client.ts";
import { isInPlaceLiveClientEffect } from "../src/interview/chat/clientEffects.ts";
import {
  appendFromChatParam,
  isAllowedInternalEntityRoute,
  parseInternalEntityLink,
  resolveReturnToChatTarget,
} from "../src/interview/kit/internalLinks.ts";
import { UnifiedProse } from "../src/interview/kit/UnifiedProse.tsx";
import LibraryPillarBar from "../src/interview/library/LibraryPillarBar.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import { QuestionPeekPane } from "../src/interview/study-pane/QuestionPeekPane.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  if (typeof node === "object") {
    const html = node.props?.dangerouslySetInnerHTML?.__html ?? "";
    const childText = "children" in node ? collectText(node.children) : "";
    return `${html}${childText}`;
  }
  return "";
}

test("internalLinks allowlist accepts canonical in-app paths and blocks external/traversal routes", () => {
  assert.equal(isAllowedInternalEntityRoute("/library/questions?code=Q-RAG-042"), true);
  assert.equal(isAllowedInternalEntityRoute("/chat?study_note=15&tab=read"), true);
  assert.equal(isAllowedInternalEntityRoute("/library/materials?doc=88"), true);
  assert.equal(isAllowedInternalEntityRoute("https://evil.example/phish"), false);
  assert.equal(isAllowedInternalEntityRoute("http://example.com"), false);
  assert.equal(isAllowedInternalEntityRoute("//evil.example/x"), false);
  assert.equal(isAllowedInternalEntityRoute("javascript:alert(1)"), false);
  assert.equal(isAllowedInternalEntityRoute("/chat/../settings"), false);
  assert.equal(isAllowedInternalEntityRoute("/chat/%2e%2e/api/v1/auth/logout"), false);
  assert.equal(isAllowedInternalEntityRoute("/library/%252e%252e/admin"), false);
  assert.equal(isAllowedInternalEntityRoute("/chat//foo"), false);
  assert.equal(isAllowedInternalEntityRoute("/chat/123 /foo"), false);
  assert.equal(isAllowedInternalEntityRoute("/dev/telemetry"), false);
  assert.equal(isAllowedInternalEntityRoute("/settings/admin"), false);
  assert.equal(isAllowedInternalEntityRoute("/settings?tab=diagnostics"), false);
  assert.equal(isAllowedInternalEntityRoute("/ops/health"), false);
  assert.equal(isAllowedInternalEntityRoute("/unknown-prefix/foo"), false);

  const parsedQ = parseInternalEntityLink("/library/questions?code=Q-RAG-042");
  assert.equal(parsedQ.kind, "question");
  assert.equal(parsedQ.shortCode, "Q-RAG-042");

  const parsedL = parseInternalEntityLink("/chat/482?study_note=15&tab=notes&section=sec-2");
  assert.equal(parsedL.kind, "lesson");
  assert.equal(parsedL.noteId, 15);
  assert.equal(parsedL.studyTab, "notes");
  assert.equal(parsedL.studySection, "sec-2");

  assert.equal(
    appendFromChatParam("/library/questions?code=Q-1", 482),
    "/library/questions?code=Q-1&from=%2Fchat%2F482",
  );
  assert.equal(resolveReturnToChatTarget("/chat/482"), "/chat/482");
  assert.equal(resolveReturnToChatTarget("/chat"), "/chat");
  assert.equal(resolveReturnToChatTarget("/settings?tab=devices"), null);
  assert.equal(resolveReturnToChatTarget("https://evil.example/chat/1"), null);
  assert.equal(resolveReturnToChatTarget("//evil.example/chat/1"), null);
  assert.equal(resolveReturnToChatTarget("/chat/../settings"), null);
});

test("isInPlaceLiveClientEffect allows same-session ?question= peek and rejects cross-session/cross-route", () => {
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat/482?question=Q-RAG-042" }, 482),
    true,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat?question=Q-RAG-042" }, 482),
    true,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat/999?question=Q-RAG-042" }, 482),
    false,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/library/questions?code=Q-RAG-042" }, 482),
    false,
  );
});

test("UnifiedProse allowLinks='internal' renders internal entity chips while stripping external links", async () => {
  const md = [
    "推荐先复盘 [RRF 倒数排名融合](/library/questions?code=Q-RAG-042)，",
    "再看 [L18 讲义](/chat?study_note=15&tab=read) 和 [评测报告](/library/materials?doc=88)。",
    "外链 [恶意钓鱼](https://evil.example/phish) 与 [非白名单](/secret/admin) 必须保持不可点击。",
  ].join("\n");

  const clicked = [];
  let tree;
  await act(async () => {
    tree = create(
      React.createElement(UnifiedProse, {
        text: md,
        allowLinks: "internal",
        activeQuestionCode: "Q-RAG-042",
        onInternalLinkClick: (href) => clicked.push(href),
      }),
    );
  });

  const anchors = tree.root.findAllByType("a");
  assert.equal(anchors.length, 3);
  assert.equal(anchors[0].props.href, "/library/questions?code=Q-RAG-042");
  assert.match(anchors[0].props.className, /cp-prose-entity-chip--question/);
  assert.match(anchors[0].props.className, /is-active/);
  assert.equal(anchors[1].props.href, "/chat?study_note=15&tab=read");
  assert.equal(anchors[2].props.href, "/library/materials?doc=88");

  // External link text remains readable but not an <a>
  const fullText = collectText(tree.toJSON());
  assert.match(fullText, /恶意钓鱼/);
  assert.match(fullText, /非白名单/);
  assert.equal(
    anchors.some((a) => String(a.props.href || "").includes("evil.example")),
    false,
  );

  // Clicking internal chip prevents default reload and fires SPA handler
  let prevented = false;
  await act(async () => {
    anchors[0].props.onClick({
      button: 0,
      metaKey: false,
      ctrlKey: false,
      shiftKey: false,
      altKey: false,
      preventDefault: () => {
        prevented = true;
      },
    });
  });
  assert.equal(prevented, true);
  assert.deepEqual(clicked, ["/library/questions?code=Q-RAG-042"]);

  await act(async () => {
    tree.unmount();
  });
});

test("LibraryPillarBar renders '返回原对话' for safe /chat from= and falls back for unsafe from=", async () => {
  let treeSafe;
  await act(async () => {
    treeSafe = create(
      React.createElement(
        MemoryRouter,
        { initialEntries: ["/library/questions?code=Q-RAG-042&from=%2Fchat%2F482"] },
        React.createElement(LibraryPillarBar, { activePillar: "questions" }),
      ),
    );
  });
  const backChat = treeSafe.root.findByProps({ "data-testid": "library-return-to-chat" });
  assert.equal(backChat.props.to, "/chat/482");
  assert.match(collectText(backChat.children), /返回原对话/);
  await act(async () => {
    treeSafe.unmount();
  });

  // Unsafe external or non-chat from= must NOT hijack return button
  for (const badFrom of ["https://evil.com", "//evil.com", "/settings?tab=devices", "/chat/../settings"]) {
    let treeBad;
    await act(async () => {
      treeBad = create(
        React.createElement(
          MemoryRouter,
          { initialEntries: [`/library/questions?from=${encodeURIComponent(badFrom)}`] },
          React.createElement(LibraryPillarBar, { activePillar: "questions" }),
        ),
      );
    });
    assert.equal(
      treeBad.root.findAllByProps({ "data-testid": "library-return-to-chat" }).length,
      0,
    );
    const fallbackLink = treeBad.root.findAllByType("a")[0];
    assert.equal(fallbackLink.props.href, "/library");
    await act(async () => {
      treeBad.unmount();
    });
  }
});

test("QuestionPeekPane loads question detail, notifies meta, and fires answer/lesson/close actions", async () => {
  const origGet = api.get.bind(api);
  api.get = async (path) => {
    if (path === "/bank/Q-RAG-042") {
      return {
        id: 42,
        short_code: "Q-RAG-042",
        title: "为什么 RRF 比线性加权更稳？",
        qtype: "open",
        topic: "七、RAG与记忆系统",
        skill: "rag",
        difficulty: 4,
        source_type: "PRIVATE",
        tags: ["七、RAG与记忆系统", "混合检索与重排融合"],
        options: ["A. 线性相加", "B. 倒数排名融合"],
        answer_html: "<p>使用 1/(k+rank) 平滑不同检索器的分数分布。</p>",
        rubric: { criteria: [{ title: "量纲异质性", detail: "BM25 无界 vs 余弦有界" }] },
        related_lesson: {
          lesson_code: "L18",
          note_id: 15,
          title: "混合检索与重排",
          study_session_id: null,
          content_format: "html_explorable",
        },
      };
    }
    throw new ApiError(404, "not found");
  };

  const loadedMeta = [];
  const answered = [];
  const openedLessons = [];
  let closed = false;

  try {
    let tree;
    await act(async () => {
      tree = create(
        React.createElement(
          MemoryRouter,
          null,
          React.createElement(QuestionPeekPane, {
            shortCode: "Q-RAG-042",
            sessionId: 482,
            onClose: () => {
              closed = true;
            },
            onAnswerInChat: (title, id) => answered.push({ title, id }),
            onOpenLesson: (noteId) => openedLessons.push(noteId),
            onLoadedMeta: (meta) => {
              if (meta) loadedMeta.push(meta);
            },
          }),
        ),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    assert.deepEqual(loadedMeta, [{ short_code: "Q-RAG-042", title: "为什么 RRF 比线性加权更稳？" }]);
    const titleEl = tree.root.findByProps({ "data-testid": "question-peek-title" });
    assert.match(collectText(titleEl.children), /RRF/);
    const fullLink = tree.root.findByProps({ "data-testid": "question-peek-open-library" });
    assert.equal(fullLink.props.to, "/library/questions?code=Q-RAG-042&from=%2Fchat%2F482");

    await act(async () => {
      tree.root.findByProps({ "data-testid": "question-peek-answer-btn" }).props.onClick();
      tree.root.findByProps({ "data-testid": "question-peek-lesson-btn" }).props.onClick();
      tree.root.findByProps({ "data-testid": "question-peek-close-btn" }).props.onClick();
    });

    assert.deepEqual(answered, [{ title: "为什么 RRF 比线性加权更稳？", id: 42 }]);
    assert.deepEqual(openedLessons, [15]);
    assert.equal(closed, true);

    await act(async () => {
      tree.unmount();
    });
  } finally {
    api.get = origGet;
  }
});

test("Questions ?code= auto-expands off-page question and degrades gracefully on 404", async () => {
  const origGet = api.get.bind(api);
  api.get = async (path) => {
    if (path.startsWith("/bank?")) {
      return { total: 0, items: [], facets: { companies: [], topics: [], sources: [] } };
    }
    if (path === "/bank/Q-OFFPAGE-9") {
      return {
        id: 909,
        short_code: "Q-OFFPAGE-9",
        title: "第 909 题：父子分块如何权衡精度与完整度？",
        qtype: "open",
        topic: "七、RAG与记忆系统",
        difficulty: 3,
        source_type: "PUBLIC",
        tags: ["七、RAG与记忆系统"],
        answer_html: "<p>子块检索，父块回填。</p>",
        rubric: ["区分检索粒度与生成上下文粒度"],
      };
    }
    if (path === "/bank/Q-MISSING") {
      throw new ApiError(404, "question not found");
    }
    return { total: 0, items: [], wrong_counts: { unresolved: 0, resolved: 0, all: 0 } };
  };

  let lastSearch = "";
  function LocationProbe() {
    const loc = useLocation();
    lastSearch = loc.search;
    return null;
  }

  try {
    // 1) Valid off-page ?code= auto-expands panel and closing clears ?code= while keeping ?from=
    let treeOk;
    await act(async () => {
      treeOk = create(
        React.createElement(
          MemoryRouter,
          { initialEntries: ["/library/questions?code=Q-OFFPAGE-9&from=%2Fchat%2F482"] },
          React.createElement(
            Routes,
            null,
            React.createElement(Route, {
              path: "/library/questions",
              element: React.createElement(
                React.Fragment,
                null,
                React.createElement(LocationProbe),
                React.createElement(Questions),
              ),
            }),
          ),
        ),
      );
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    const panel = treeOk.root.findByProps({ "data-testid": "deeplink-question-panel" });
    assert.match(collectText(panel.children), /Q-OFFPAGE-9/);
    assert.match(collectText(panel.children), /子块检索，父块回填/);

    await act(async () => {
      treeOk.root.findByProps({ "data-testid": "deeplink-close-btn" }).props.onClick();
    });
    assert.equal(lastSearch.includes("code="), false);
    assert.equal(lastSearch.includes("from=%2Fchat%2F482"), true);
    await act(async () => {
      treeOk.unmount();
    });

    // 2) 404 ?code= shows gentle warm fallback + search downgrade
    let tree404;
    await act(async () => {
      tree404 = create(
        React.createElement(
          MemoryRouter,
          { initialEntries: ["/library/questions?code=Q-MISSING&from=%2Fchat%2F482"] },
          React.createElement(
            Routes,
            null,
            React.createElement(Route, {
              path: "/library/questions",
              element: React.createElement(
                React.Fragment,
                null,
                React.createElement(LocationProbe),
                React.createElement(Questions),
              ),
            }),
          ),
        ),
      );
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    const notFound = tree404.root.findByProps({ "data-testid": "deeplink-question-not-found" });
    assert.match(collectText(notFound.children), /Q-MISSING/);
    await act(async () => {
      tree404.root.findByProps({ "data-testid": "deeplink-fallback-search-btn" }).props.onClick();
    });
    assert.equal(lastSearch.includes("code="), false);
    assert.equal(lastSearch.includes("q=Q-MISSING"), true);
    await act(async () => {
      tree404.unmount();
    });
  } finally {
    api.get = origGet;
  }
});
