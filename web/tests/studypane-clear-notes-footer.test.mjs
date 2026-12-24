import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { ChatSessionHeader } from "../src/interview/chat/ChatSessionHeader.tsx";
import { StudySplitPane } from "../src/interview/study-pane/StudySplitPane.tsx";

const h = React.createElement;

function withDom(fn) {
  const origDoc = globalThis.document;
  const origWin = globalThis.window;
  const listeners = new Map();
  globalThis.document = {
    addEventListener(type, cb) {
      listeners.set(type, cb);
    },
    removeEventListener(type) {
      listeners.delete(type);
    },
  };
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  };
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      globalThis.document = origDoc;
      globalThis.window = origWin;
    });
}

test("Study chat header shows clear-chat confirmation popover and synthesize-note trigger", async () => {
  await withDom(async () => {
    let cleared = 0;
    let synthesized = 0;
    let view;
    await act(async () => {
      view = create(
        h(ChatSessionHeader, {
          mobile: false,
          english: false,
          title: "RAG 精讲",
          studyOpen: true,
          messageCount: 4,
          canClearChat: true,
          onClearChat: async () => {
            cleared += 1;
          },
          canSynthesizeNote: true,
          onSynthesizeNote: async () => {
            synthesized += 1;
          },
          onIntake: () => {},
          onPodcast: () => {},
          onDebrief: () => {},
          onVoice: () => {},
        }),
      );
    });

    const synthBtn = view.root.findByProps({ "data-testid": "study-header-synthesize-note-btn" });
    await act(async () => synthBtn.props.onClick());
    assert.equal(synthesized, 1);

    // Clear chat requires clicking confirm inside the popover (prevents accidental wipe)
    const clearBtn = view.root.findByProps({ "data-testid": "study-header-clear-chat-btn" });
    await act(async () => clearBtn.props.onClick());
    assert.equal(cleared, 0);

    const popover = view.root.findByProps({ "data-testid": "study-clear-confirm-popover" });
    assert.ok(popover);
    const confirmBtn = view.root.findByProps({ "data-testid": "study-clear-confirm-btn" });
    await act(async () => {
      await confirmBtn.props.onClick();
    });
    assert.equal(cleared, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "study-clear-confirm-popover" }).length, 0);
    await act(async () => view.unmount());
  });
});

test("StudySplitPane omits legacy study-new-session-btn and lets user append AI note draft into personal notes", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/curriculum")) {
      return Response.json({
        items: [
          {
            id: 7,
            note_id: 7,
            external_key: "rag-03",
            title: "RAG 检索与重排",
            mastery_status: "IN_PROGRESS",
            last_study_session_id: 12,
            has_personal_notes: true,
            section_count: 2,
            due_cards_count: 1,
            total_cards_count: 2,
            mastered_cards_count: 0,
            version_id: 1,
            updated_at: "2026-12-24T00:00:00Z",
          },
        ],
        total_due_cards: 1,
      });
    }
    if (path.endsWith("/study/notes/7")) {
      return Response.json({
        id: 7,
        note_id: 7,
        version_id: 1,
        title: "RAG 检索与重排",
        body: "## 1. RRF",
        kind: "curriculum",
        personal_notes_md: "## 已有笔记\n- 原有要点",
        personal_notes_updated_at: "2026-12-24T00:00:00Z",
        sections: [],
        due_cards_count: 1,
        total_cards_count: 2,
        updated_at: "2026-12-24T00:00:00Z",
      });
    }
    return Response.json({ items: [] });
  };

  await withDom(async () => {
    let draftCleared = 0;
    let view;
    try {
      await act(async () => {
        view = create(
          h(StudySplitPane, {
            noteId: 7,
            tab: "notes",
            onTabChange: () => {},
            onSelectLesson: () => {},
            onClose: () => {},
            onAsk: () => {},
            repoScanAllowed: false,
            liveDeviceOnline: false,
            cloudSourceAllowed: false,
            noteDraft: {
              markdown: "### 新增对话提炼\n- Cross-Encoder 候选池压在 Top-20",
              model: "deepseek-v4-flash",
              messageCount: 4,
            },
            canSynthesizeFromChat: true,
            onRequestSynthesizeNote: () => {},
            onClearNoteDraft: () => {
              draftCleared += 1;
            },
          }),
        );
        await new Promise((r) => setTimeout(r, 30));
      });

      assert.equal(view.root.findAllByProps({ "data-testid": "study-new-session-btn" }).length, 0);
      assert.ok(view.root.findByProps({ "data-testid": "study-note-draft-card" }));

      const appendBtn = view.root.findByProps({ "data-testid": "study-note-draft-append-btn" });
      await act(async () => appendBtn.props.onClick());
      assert.equal(draftCleared, 1);

      const textarea = view.root.findByProps({ "data-testid": "study-personal-notes-textarea" });
      assert.match(textarea.props.value, /已有笔记/);
      assert.match(textarea.props.value, /Cross-Encoder 候选池压在 Top-20/);

      // A draft bound to a different lesson noteId must never render on lesson #7.
      await act(async () => {
        view.update(
          h(StudySplitPane, {
            noteId: 7,
            tab: "notes",
            onTabChange: () => {},
            onSelectLesson: () => {},
            onClose: () => {},
            onAsk: () => {},
            repoScanAllowed: false,
            liveDeviceOnline: false,
            cloudSourceAllowed: false,
            noteDraft: {
              noteId: 99,
              markdown: "### 另一节课草稿（不得串课）",
              model: "deepseek-v4-flash",
              messageCount: 2,
            },
            canSynthesizeFromChat: true,
            onRequestSynthesizeNote: () => {},
            onClearNoteDraft: () => {},
          }),
        );
      });
      assert.equal(view.root.findAllByProps({ "data-testid": "study-note-draft-card" }).length, 0);
    } finally {
      if (view) await act(async () => view.unmount());
      globalThis.fetch = origFetch;
    }
  });
});
