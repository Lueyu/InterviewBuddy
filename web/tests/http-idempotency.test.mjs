import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { createRequestId } from "../src/lib/requestId.ts";
import { createFeedbackId } from "../src/api/feedback.ts";
import { examRequest, forgetExamRequest } from "../src/interview/exam/examRequest.ts";

function httpOrigin(t, available = true) {
  const data = new Map();
  for (const [key, value] of Object.entries({
    crypto: { getRandomValues: webcrypto.getRandomValues.bind(webcrypto) },
    sessionStorage: available ? {
      getItem: (k) => data.get(k) ?? null,
      setItem: (k,v) => data.set(k,v),
      removeItem: (k) => data.delete(k),
    } : null,
  })) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    t.after(() => saved ? Object.defineProperty(globalThis, key, saved) : delete globalThis[key]);
  }
  return data;
}

const body = { kind: "bank_exam", interview_agent: { topic: "异步 🌐", source: "ai_live" } };

test("LAN requests and feedback receive independent UUID v4 ids without secure-context APIs", (t) => {
  httpOrigin(t);
  const ids = new Set([createFeedbackId(), ...Array.from({ length: 48 }, createRequestId)]);
  assert.equal(ids.size, 49);
  for (const id of ids) {
    assert.match(id, /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
  }
});

test("exam retry across LAN reloads matches existing SHA-256, isolated by workspace and content", (t) => {
  const storage = httpOrigin(t);
  const first = examRequest("workspace-a", body);
  const hash = Array.from(createHash("sha256").update(JSON.stringify(body)).digest()).join(".");
  assert.equal(storage.get(first.scope), hash + ":" + first.key);
  assert.deepEqual(examRequest(first.scope, body), first);
  assert.notEqual(examRequest("workspace-b", body, first).key, first.key);
  const second = examRequest(first.scope, { ...body, question_count: 5 }, first);
  assert.notEqual(first.key, second.key);
  forgetExamRequest(first);
  assert.ok(storage.has(second.scope));
  forgetExamRequest(second);
  assert.equal(storage.has(second.scope), false);
  assert.notEqual(examRequest(first.scope, body).key, first.key);
});

test("blocked storage still supports exact in-memory retry without retaining the draft", (t) => {
  httpOrigin(t, false);
  const first = examRequest("current", body);
  assert.ok(!JSON.stringify(first).includes(body.interview_agent.topic));
  assert.equal(examRequest("current", body, first), first);
  assert.notEqual(examRequest("changed", body, first).key, first.key);
  assert.doesNotThrow(() => forgetExamRequest(first));
});
