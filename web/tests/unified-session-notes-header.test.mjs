import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { act, create } from "react-test-renderer";

const h = React.createElement;

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join("");
  return textContent(node.children);
}

test("ChatSessionHeader renders all 4 session note states and routes forceFull through the overflow menu", async () => {
  const { ChatSessionHeader } = await import("../src/interview/chat/ChatSessionHeader.tsx");
  const events = [];
  const baseNote = {
    status: "idle",
    label: "整理笔记",
    mobileLabel: "笔记",
    newTurnCount: 2,
    canOrganize: true,
    busy: false,
    noteId: null,
    noteTitle: null,
    viewNoteUrl: "/library/materials",
    error: "",
    conflict: false,
    onPrimaryAction: () => events.push("primary"),
    onForceFull: () => events.push("force_full"),
  };

  let view;
  await act(async () => {
    view = create(
      h(ChatSessionHeader, {
        mobile: false,
        english: false,
        title: "RAG 混合检索复盘",
        turnCount: 4,
        sessionNote: baseNote,
        onOpenNote: (url) => events.push(`open:${url}`),
        onStudy: () => events.push("study"),
        onIntake: () => events.push("intake"),
        onPodcast: () => events.push("podcast"),
        onVoiceCompanion: () => events.push("voice"),
        onDeleteSession: () => events.push("delete"),
      }),
    );
  });

  // 1. Idle state triggers primary organize
  const btn1 = view.root.findByProps({ "data-testid": "session-header-note-btn" });
  assert.match(textContent(btn1), /整理笔记/);
  await act(async () => btn1.props.onClick());
  assert.deepEqual(events, ["primary"]);

  // 2. Running state disables button and shows live stage label
  await act(async () => {
    view.update(
      h(ChatSessionHeader, {
        mobile: false,
        english: false,
        title: "RAG 混合检索复盘",
        turnCount: 4,
        sessionNote: { ...baseNote, status: "running", label: "提炼结构…", busy: true },
        onIntake: () => {},
        onPodcast: () => {},
        onVoiceCompanion: () => {},
      }),
    );
  });
  const btn2 = view.root.findByProps({ "data-testid": "session-header-note-btn" });
  assert.equal(btn2.props.disabled, true);
  assert.match(textContent(btn2), /提炼结构…/);

  // 3. Needs-update state shows +N dot and overflow menu exposes Open + Force Full Recompile
  await act(async () => {
    view.update(
      h(ChatSessionHeader, {
        mobile: false,
        english: false,
        title: "RAG 混合检索复盘",
        turnCount: 6,
        sessionNote: {
          ...baseNote,
          status: "needs_update",
          label: "更新笔记 +2",
          noteId: 42,
          viewNoteUrl: "/library/materials?note=42",
        },
        onOpenNote: (url) => events.push(`open:${url}`),
        onIntake: () => {},
        onPodcast: () => {},
        onVoiceCompanion: () => {},
      }),
    );
  });
  const btn3 = view.root.findByProps({ "data-testid": "session-header-note-btn" });
  assert.match(btn3.props.className, /is-accent/);
  assert.match(textContent(btn3), /更新笔记 \+2/);

  const moreBtn = view.root.findByProps({ "data-testid": "session-header-more-btn" });
  await act(async () => moreBtn.props.onClick());
  await act(async () => {
    view.root.findByProps({ "data-testid": "session-more-open-note" }).props.onClick();
  });
  await act(async () => moreBtn.props.onClick());
  await act(async () => {
    view.root.findByProps({ "data-testid": "session-more-force-full-note" }).props.onClick();
  });
  assert.deepEqual(events, ["primary", "open:/library/materials?note=42", "force_full"]);

  // 4. Failed state renders inline alert banner
  await act(async () => {
    view.update(
      h(ChatSessionHeader, {
        mobile: false,
        english: false,
        title: "RAG 混合检索复盘",
        turnCount: 6,
        sessionNote: { ...baseNote, status: "failed", label: "重试整理", error: "模型响应超时" },
        onIntake: () => {},
        onPodcast: () => {},
        onVoiceCompanion: () => {},
      }),
    );
  });
  const errBanner = view.root.findByProps({ "data-testid": "session-header-note-error" });
  assert.match(textContent(errBanner), /模型响应超时/);

  // 5. Conflict state renders conflict banner with version link
  await act(async () => {
    view.update(
      h(ChatSessionHeader, {
        mobile: false,
        english: false,
        title: "RAG 混合检索复盘",
        turnCount: 6,
        sessionNote: {
          ...baseNote,
          status: "synced",
          label: "查看笔记",
          noteId: 42,
          viewNoteUrl: "/library/materials?note=42",
          conflict: true,
        },
        onOpenNote: (url) => events.push(`conflict:${url}`),
        onIntake: () => {},
        onPodcast: () => {},
        onVoiceCompanion: () => {},
      }),
    );
  });
  const conflictBanner = view.root.findByProps({ "data-testid": "session-header-note-conflict" });
  assert.match(textContent(conflictBanner), /冲突草稿/);
  await act(async () => {
    conflictBanner.findByType("button").props.onClick();
  });
  assert.ok(events.includes("conflict:/library/materials?note=42"));
  await act(async () => view.unmount());
});

test("resolveActiveNoteJob preserves same-ID retry RUNNING and poll completion while yielding to fresher server state", async () => {
  const { resolveActiveNoteJob } = await import("../src/interview/chat/MaterialCards.tsx");
  const failedServer = { id: 10, request_id: "r1", status: "FAILED" };
  const retriedLive = { id: 10, request_id: "r1", status: "RUNNING", stage: "synthesizing" };
  // Same-ID /retry: newer live RUNNING must override stale cached FAILED
  assert.equal(resolveActiveNoteJob({ job: retriedLive, at: 1500 }, failedServer, 1000)?.status, "RUNNING");
  // Immediate poll SUCCEEDED must override older cached RUNNING
  const runningServer = { id: 10, request_id: "r1", status: "RUNNING" };
  const succeededLive = { id: 10, request_id: "r1", status: "SUCCEEDED", note_id: 7 };
  assert.equal(resolveActiveNoteJob({ job: succeededLive, at: 2000 }, runningServer, 1000)?.status, "SUCCEEDED");
  // Cross-tab / refetch completion (serverUpdatedAt > liveAt) must override older liveJob
  const newerServer = { id: 10, request_id: "r1", status: "SUCCEEDED", note_id: 7 };
  assert.equal(resolveActiveNoteJob({ job: retriedLive, at: 1500 }, newerServer, 2500)?.status, "SUCCEEDED");
  // Higher job ID from server always wins
  const higherServer = { id: 11, request_id: "r2", status: "RUNNING" };
  assert.equal(resolveActiveNoteJob({ job: succeededLive, at: 9999 }, higherServer, 1000)?.id, 11);
});

test("ActiveSessionBarProvider publishes active session state and clears on unmount", async () => {
  const { ActiveSessionBarProvider, useActiveSessionBar, usePublishActiveSessionBar } = await import(
    "../src/interview/layout/ActiveSessionBarContext.tsx"
  );
  const snapshots = [];

  function Consumer() {
    const active = useActiveSessionBar();
    snapshots.push(active ? active.title : null);
    return null;
  }

  function Publisher({ show }) {
    usePublishActiveSessionBar(
      show
        ? {
            sessionId: 9,
            title: "Raft PreVote 深挖",
            turnCount: 3,
            studyOpen: false,
            note: {
              status: "needs_update",
              label: "更新笔记 +1",
              mobileLabel: "笔记 +1",
              newTurnCount: 1,
              canOrganize: true,
              busy: false,
              noteId: 7,
              noteTitle: "Raft 笔记",
              viewNoteUrl: "/library/materials?note=7",
              error: "",
              conflict: false,
              onPrimaryAction: () => {},
              onForceFull: () => {},
            },
            onVoiceCompanion: () => {},
            onIntake: () => {},
            onPodcast: () => {},
          }
        : null,
    );
    return null;
  }

  let view;
  await act(async () => {
    view = create(h(ActiveSessionBarProvider, null, h(Consumer), h(Publisher, { show: true })));
  });
  assert.equal(snapshots.at(-1), "Raft PreVote 深挖");

  await act(async () => {
    view.update(h(ActiveSessionBarProvider, null, h(Consumer), h(Publisher, { show: false })));
  });
  assert.equal(snapshots.at(-1), null);
  await act(async () => view.unmount());
});
