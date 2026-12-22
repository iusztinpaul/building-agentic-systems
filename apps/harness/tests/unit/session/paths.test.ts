import { describe, expect, test } from "bun:test";
import { dirname } from "node:path";
import { sessionPath, sessionsDirFor, subagentSessionPath } from "../../../src/session/paths";

describe("session paths", () => {
  test("sessions are grouped per project directory", () => {
    expect(dirname(sessionPath("/repo/x", "abc"))).toBe(sessionsDirFor("/repo/x"));
    expect(sessionsDirFor("/repo/x")).not.toBe(sessionsDirFor("/repo/y"));
  });

  test("a sub-agent session sits in a folder named after its parent session", () => {
    const parent = sessionPath("/repo/x", "parent-id");
    const sub = subagentSessionPath("/repo/x", "parent-id", "sub-id");
    expect(`${dirname(sub)}.jsonl`).toBe(parent);
  });
});
