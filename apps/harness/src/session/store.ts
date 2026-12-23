import { appendFileSync } from "node:fs";
import { dirname } from "node:path";
import type { Message } from "../messages";
import { ensureDir } from "./paths";

export interface MetaLine {
  kind: "meta";
  ts: string;
  cwd: string;
  sessionId: string;
}
export interface MessageLine {
  kind: "message";
  ts: string;
  role: Message["role"];
  content: Message["content"];
}
export interface EventLine {
  kind: "event";
  ts: string;
  name: string;
  data: unknown;
}

export type SessionLine = MetaLine | MessageLine | EventLine;

/** Append-only JSONL log of one session. Each resume adds a `meta` line that marks the restart. */
export class SessionStore {
  readonly path: string;
  readonly sessionId: string;

  constructor(path: string, sessionId: string, cwd: string, fresh: boolean) {
    this.path = path;
    this.sessionId = sessionId;
    ensureDir(dirname(path));
    this.writeLine({ kind: "meta", ts: now(), cwd, sessionId });
    if (!fresh) this.writeLine({ kind: "event", ts: now(), name: "resumed", data: { sessionId } });
  }

  appendMessage(message: Message): void {
    this.writeLine({
      kind: "message",
      ts: now(),
      role: message.role,
      content: message.content,
    });
  }

  appendEvent(name: string, data: unknown): void {
    this.writeLine({ kind: "event", ts: now(), name, data });
  }

  private writeLine(obj: SessionLine): void {
    appendFileSync(this.path, `${JSON.stringify(obj)}\n`);
  }
}

function now(): string {
  return new Date().toISOString();
}
