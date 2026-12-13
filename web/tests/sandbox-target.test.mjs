import assert from "node:assert/strict";
import test from "node:test";
import { onlineTarget } from "../src/interview/exam/sandboxTarget.ts";

const both = { paired_devices: ["1","2"], online_devices: ["1"] };
const single = { paired_devices: ["1"], online_devices: ["1"] };

test("an unknown or disconnected computer cannot receive exam code", () => {
  for (const status of [null, {}, {paired_devices:["1"]}, {online_devices:["1"]}, {...single,online_devices:[]}]) {
    assert.equal(onlineTarget(status, "1"), undefined);
  }
  assert.equal(onlineTarget(single, ""), 1);
});

test("multiple paired devices require explicit selection, even with only one online", () => {
  assert.equal(onlineTarget(both, ""), undefined);
  assert.equal(onlineTarget(both, "1"), 1);
  assert.equal(onlineTarget(both, "2"), undefined);
});

test("a stale selection cannot switch the destination after refresh", () => {
  assert.equal(onlineTarget(single, "2"), undefined);
  for (const id of ["0", "-3", "12abc", "9007199254740993"]) {
    assert.equal(onlineTarget({paired_devices:[id], online_devices:[id]}, ""), undefined);
  }
});
