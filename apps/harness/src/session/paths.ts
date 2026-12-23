import { createHash, randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const treeDir = (): string => join(homedir(), ".tree");
export const projectsDir = (): string => join(treeDir(), "projects");

/**
 * Group sessions by project without the real path in a file name. The `meta` line of each
 * session holds the path.
 */
export function cwdHash(cwd: string): string {
  return createHash("sha256").update(cwd).digest("hex").slice(0, 12);
}

export function sessionsDirFor(cwd: string): string {
  return join(projectsDir(), cwdHash(cwd));
}

export function sessionPath(cwd: string, id: string): string {
  return join(sessionsDirFor(cwd), `${id}.jsonl`);
}

export function subagentSessionPath(
  cwd: string,
  parentSessionId: string,
  subagentId: string,
): string {
  return join(sessionsDirFor(cwd), parentSessionId, `${subagentId}.jsonl`);
}

export function newSessionId(): string {
  return randomUUID();
}

export function ensureDir(path: string): void {
  mkdirSync(path, { recursive: true });
}
