import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

test("useStudyPaneController opens a fresh session when switching to an unlinked lesson from an existing session", async () => {
  const src = await readFile(
    new URL("../src/interview/chat/useStudyPaneController.ts", import.meta.url),
    "utf8",
  );
  assert.match(
    src,
    /if \(!lesson\.last_study_session_id && sessionId\)\s*\{\s*navigate\(`\/chat\?study_note=\$\{lesson\.id\}&tab=read`\);\s*return;\s*\}/,
  );
});

test("useChatTurnEngine preserves sticky resume role on implicit follow-up turns to protect Prefix KV-Cache", async () => {
  const src = await readFile(
    new URL("../src/interview/chat/useChatTurnEngine.ts", import.meta.url),
    "utf8",
  );
  assert.match(src, /const explicitSlashRole = \/\^\\\/\[a-z\]\+\(\?:\\s\+\|\$\)\/i\.test\(effectiveRaw\.trim\(\)\)/);
  assert.match(src, /!roleClearedRef\.current/);
  assert.match(src, /!activeReportId/);
  assert.match(src, /!outgoingStudyContext\?\.action/);
  assert.match(src, /lastCompleted\?\.agent_role === "resume"/);
  assert.match(src, /await sendMessage\(parsed\.content, stickyRole,/);
});
