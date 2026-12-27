import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { attachmentLabel } from "../src/interview/chat/chatWorkspaceHelpers.ts";
import { inferModelCapabilities } from "../src/interview/chat/ModelPickerButton.tsx";

test("attachmentLabel renders direct multimodal and document passthrough modes cleanly", () => {
  assert.equal(attachmentLabel({ kind: "image", mode: "vision_direct" }, false), "视觉直传");
  assert.equal(attachmentLabel({ kind: "image", mode: "vision_direct" }, true), "Vision");
  assert.equal(attachmentLabel({ kind: "document", mode: "doc_direct" }, false), "文档直传");
  assert.equal(attachmentLabel({ kind: "document", mode: "text_direct" }, true), "Document");
});

test("inferModelCapabilities recognizes qwen omni and newer qwen-vl models", () => {
  assert.equal(inferModelCapabilities("qwen3-omni").vision, true);
  assert.equal(inferModelCapabilities("qwen3.5-vl-72b").vision, true);
  assert.equal(inferModelCapabilities("deepseek-chat").vision, false);
});

test("useChatTurnEngine and ChatMessageThread preserve failed upload files and show vision recovery", () => {
  const engineSrc = fs.readFileSync(
    path.resolve("src/interview/chat/useChatTurnEngine.ts"),
    "utf8",
  );
  assert.match(engineSrc, /guardVisionModelForImages/);
  assert.match(engineSrc, /VISION_MODEL_REQUIRED/);
  assert.match(engineSrc, /retryLastFailedUpload/);
  assert.match(engineSrc, /restoreLastFailedUpload/);
  assert.match(engineSrc, /form\.set\("import_mode"/);

  const threadSrc = fs.readFileSync(
    path.resolve("src/interview/chat/ChatMessageThread.tsx"),
    "utf8",
  );
  assert.match(threadSrc, /chat-retry-failed-upload-btn/);
  assert.match(threadSrc, /chat-restore-failed-upload-btn/);
  assert.match(threadSrc, /vision_model_required/);
});
