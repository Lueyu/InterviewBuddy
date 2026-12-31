import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("SelectionAskPopover preserves study-pane compatibility while adding messageId & excludeSelector", () => {
  const src = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/study-pane/SelectionAskPopover.tsx"),
    "utf8",
  );
  assert.match(src, /messageId\?:\s*number \| null/);
  assert.match(src, /excludeSelector\?:\s*string/);
  assert.match(src, /requireMessageAnchor\?:\s*boolean/);
  assert.match(src, /data-message-id/);
  assert.match(src, /data-message-role/);
  assert.match(src, /primaryLabel \|\| copy\("问这段", "Ask this"\)/);
});

test("SideQuestionPane honors Figma Page 13 contracts: lazy draft, zero decorative left bar, demo lock, no !important", () => {
  const tsx = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/SideQuestionPane.tsx"),
    "utf8",
  ) + "\n" + fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/SideQuestionMessage.tsx"),
    "utf8",
  );
  const css = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/sideQuestionPane.css"),
    "utf8",
  );
  assert.match(tsx, /emitGlobalEffects:\s*false/);
  assert.match(tsx, /side-question-pane/);
  assert.match(tsx, /side-quote-anchor-card/);
  assert.match(tsx, /side-thread-switcher-menu/);
  assert.match(tsx, /side-pane-skeleton/);
  assert.match(tsx, /side-demo-readonly-bar/);
  assert.match(tsx, /去配置模型/);
  assert.match(tsx, /重试这条追问/);
  assert.match(tsx, /登录解锁追问/);
  assert.equal(/!\s*important/i.test(css), false, "sideQuestionPane.css must not add !important");
  assert.equal(/border-left:\s*[3-9]px/i.test(css), false, "No decorative left color bars");
  assert.match(css, /\.cp-sq-input[\s\S]*font-size:\s*16px/);
});

test("ChatWorkspace mounts SelectionAskPopover on chat scroll and wires conditional header pill", () => {
  const ws = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/ChatWorkspace.tsx"),
    "utf8",
  );
  const hdr = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/ChatSessionHeader.tsx"),
    "utf8",
  );
  const thread = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/ChatMessageThread.tsx"),
    "utf8",
  );
  assert.match(ws, /<SelectionAskPopover/);
  assert.match(ws, /requireMessageAnchor/);
  assert.match(ws, /openSideDraft/);
  assert.match(hdr, /sideThreadCount > 0 \|\| sideQuestionOpen/);
  assert.match(hdr, /header-side-question-btn/);
  assert.match(thread, /data-message-id=\{message\.id\}/);
  assert.match(thread, /data-message-id=\{effectiveMessage\.id\}/);
});

test("SideQuestion review-fix invariants: sync send lock, handoff error retention, global-effect gate, mobile hit-area", () => {
  const pane = fs.readFileSync(path.join(WEB_ROOT, "src/interview/chat/SideQuestionPane.tsx"), "utf8");
  const ctrl = fs.readFileSync(path.join(WEB_ROOT, "src/interview/chat/useSideQuestionController.ts"), "utf8");
  const conv = fs.readFileSync(path.join(WEB_ROOT, "src/interview/chat/useConversation.ts"), "utf8");
  const css = fs.readFileSync(path.join(WEB_ROOT, "src/interview/chat/sideQuestionPane.css"), "utf8");

  assert.match(pane, /sendingRef\.current/);
  assert.match(pane, /onThreadCreated\(newlyCreated,\s*\{/);
  assert.match(pane, /\.catch\(\(err\)\s*=>\s*setSendError\(normalizeError\(err\)\)\)/);
  assert.match(ctrl, /activeSessionIdRef/);
  assert.match(ctrl, /sideThreadsRef/);
  assert.match(ctrl, /listSeqRef/);
  assert.match(conv, /if \(!emitGlobal \|\| !sessionId \|\| !activeSessionId\) return;/);
  assert.match(css, /\.interview-app \.cp-sq-switcher-btn\s*\{[\s\S]*?position:\s*relative;/);
  assert.match(css, /\.cp-sq-switcher-btn::after,\s*\.interview-app \.cp-sq-jump-link::after\s*\{[\s\S]*?inset-inline:\s*-2px;/);
});
