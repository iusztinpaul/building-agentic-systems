import { matchesRule } from "../permissions/policy";
import type { HookConfig, HookDefinition, HookEvent } from "./config";

const HOOK_TIMEOUT_MS = 5000;

/**
 * The JSON that a hook may write to stdout. Other output is allowed and has no effect. A
 * non-zero exit code blocks, the same as `decision: "block"`. `prompt` replaces the user's
 * prompt and applies only to `UserPromptSubmit`.
 */
export interface HookStdoutParsed {
  decision?: "block" | "allow";
  reason?: string;
  prompt?: string;
}

export interface HookRunResult {
  command: string;
  exitCode: number;
  parsed?: HookStdoutParsed;
  raw: string;
}

export function matchHooks(
  event: HookEvent,
  cfg: HookConfig,
  toolName?: string,
  input?: Record<string, unknown>,
): HookDefinition[] {
  const defs = cfg[event] ?? [];
  if (event === "UserPromptSubmit" || event === "Stop") return defs;
  if (!toolName) return [];
  return defs.filter((d) => {
    if (!d.matcher) return true;
    return matchesRule({ pattern: d.matcher, decision: "allow" }, toolName, input ?? {});
  });
}

/**
 * Run a hook as a shell command with `context` as JSON on stdin.
 *
 * A hook may exit without reading stdin, which raises `EPIPE`. Bun reports it from `write` on
 * Linux and from `end` on macOS, so both calls are awaited inside the `try`.
 */
export async function runHook(
  def: HookDefinition,
  context: Record<string, unknown>,
): Promise<HookRunResult> {
  const proc = Bun.spawn(["bash", "-c", def.command], {
    stdin: "pipe",
    stdout: "pipe",
    stderr: "inherit",
  });

  const stdin = proc.stdin as unknown as {
    write: (s: string) => unknown;
    end: () => unknown;
  };
  try {
    await stdin.write(`${JSON.stringify(context)}\n`);
    await stdin.end();
  } catch (err) {
    if ((err as { code?: string }).code !== "EPIPE") throw err;
  }

  const timeout = setTimeout(() => proc.kill(), HOOK_TIMEOUT_MS);
  try {
    const raw = await new Response(proc.stdout).text();
    const exitCode = await proc.exited;
    let parsed: HookStdoutParsed | undefined;
    const trimmed = raw.trim();
    if (trimmed) {
      try {
        parsed = JSON.parse(trimmed) as HookStdoutParsed;
      } catch {}
    }
    return { command: def.command, exitCode, parsed, raw };
  } finally {
    clearTimeout(timeout);
  }
}

export async function runMatchingHooks(
  event: HookEvent,
  cfg: HookConfig,
  context: Record<string, unknown>,
  opts: { toolName?: string; input?: Record<string, unknown> } = {},
): Promise<{
  blocked: boolean;
  reason?: string;
  modifiedPrompt?: string;
  fires: HookRunResult[];
}> {
  const defs = matchHooks(event, cfg, opts.toolName, opts.input);
  const fires: HookRunResult[] = [];
  let blocked = false;
  let reason: string | undefined;
  let modifiedPrompt: string | undefined;

  for (const d of defs) {
    const result = await runHook(d, { event, ...context });
    fires.push(result);
    if (result.exitCode !== 0 || result.parsed?.decision === "block") {
      blocked = true;
      reason = reason ?? result.parsed?.reason ?? `hook exit=${result.exitCode}`;
      break;
    }
    if (event === "UserPromptSubmit" && typeof result.parsed?.prompt === "string") {
      modifiedPrompt = result.parsed.prompt;
    }
  }

  return { blocked, reason, modifiedPrompt, fires };
}
