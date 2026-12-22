import { describe, expect, test } from "bun:test";
import { join } from "node:path";
import type { Message } from "../../../src/messages";
import { loadSession } from "../../../src/session/resume";
import { SessionStore } from "../../../src/session/store";
import { mkTmpDir } from "../../helpers/tmp-fs";

const MESSAGES: Message[] = [
  { role: "user", content: "do the thing" },
  {
    role: "assistant",
    content: [{ type: "tool_use", id: "call_1", name: "glob", input: { pattern: "**/*.ts" } }],
  },
  {
    role: "user",
    content: [
      { type: "tool_result", tool_use_id: "call_1", tool_name: "glob", content: "a.ts\nb.ts" },
    ],
  },
  { role: "assistant", content: [{ type: "text", text: "found two" }] },
];

describe("SessionStore → loadSession roundtrip", () => {
  test("messages survive a resume, events are left out", () => {
    const cwd = mkTmpDir();
    const path = join(cwd, "sess-1.jsonl");

    const store = new SessionStore(path, "sess-1", cwd, true);
    for (const message of MESSAGES.slice(0, 3)) store.appendMessage(message);
    store.appendEvent("permission", { decision: "allow" });
    const resumed = new SessionStore(path, "sess-1", cwd, false);
    for (const message of MESSAGES.slice(3)) resumed.appendMessage(message);

    expect(loadSession(path)).toEqual({ sessionId: "sess-1", messages: MESSAGES });
  });
});
