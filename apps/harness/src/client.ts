import { GoogleGenAI } from "@google/genai";
import { DEFAULT_MODEL } from "./constants";
import type { Message, StreamEvent } from "./messages";
import { type AnyTool, toGeminiTools } from "./tools/gemini";

export { DEFAULT_MODEL };

export function createClient(): GoogleGenAI {
  const apiKey = process.env.GOOGLE_API_KEY;
  if (!apiKey) {
    throw new Error(
      "GOOGLE_API_KEY is not set. Run via `make harness-run` from the repo root (loads ../../.env), or export it yourself.",
    );
  }
  return new GoogleGenAI({ apiKey });
}

type GeminiPart =
  | { text: string }
  | {
      functionCall: { name: string; args: Record<string, unknown> };
      thoughtSignature?: string;
    }
  | { functionResponse: { name: string; response: Record<string, unknown> } };

type GeminiContent = { role: "user" | "model"; parts: GeminiPart[] };

/**
 * System messages are skipped, because the system prompt goes in `config.systemInstruction`.
 * Gemini reads `thoughtSignature` from the part, not from inside `functionCall`.
 */
function toGeminiContents(messages: Message[]): GeminiContent[] {
  const out: GeminiContent[] = [];
  for (const m of messages) {
    if (m.role === "system") continue;
    const blocks =
      typeof m.content === "string" ? [{ type: "text" as const, text: m.content }] : m.content;

    const parts: GeminiPart[] = [];
    for (const b of blocks) {
      if (b.type === "text") {
        parts.push({ text: b.text });
      } else if (b.type === "tool_use") {
        parts.push({
          functionCall: { name: b.name, args: b.input ?? {} },
          ...(b.thought_signature ? { thoughtSignature: b.thought_signature } : {}),
        });
      } else if (b.type === "tool_result") {
        const response: Record<string, unknown> = { result: b.content };
        if (b.is_error) response.error = true;
        parts.push({
          functionResponse: { name: b.tool_name, response },
        });
      }
    }

    const role: "user" | "model" = m.role === "assistant" ? "model" : "user";
    out.push({ role, parts });
  }
  return out;
}

export interface StreamTextOptions {
  messages: Message[];
  systemInstruction?: string;
  tools?: AnyTool[];
  model?: string;
}

/**
 * Reads the parts directly. The SDK getters `chunk.text` and `chunk.functionCalls` log a warning
 * when one chunk holds both kinds of part.
 */
export async function* streamText(
  client: GoogleGenAI,
  opts: StreamTextOptions,
): AsyncGenerator<StreamEvent> {
  const { messages, systemInstruction, tools, model = DEFAULT_MODEL } = opts;

  const config: Record<string, unknown> = {};
  if (systemInstruction) config.systemInstruction = systemInstruction;
  if (tools?.length) {
    config.tools = toGeminiTools(tools);
  }

  const response = await client.models.generateContentStream({
    model,
    contents: toGeminiContents(messages),
    config: Object.keys(config).length ? config : undefined,
  });

  for await (const chunk of response) {
    const parts = chunk.candidates?.[0]?.content?.parts ?? [];
    for (const part of parts) {
      if (typeof part.text === "string" && part.text.length > 0) {
        yield { type: "text_delta", text: part.text };
      } else if (part.functionCall?.name) {
        yield {
          type: "function_call",
          name: part.functionCall.name,
          args: part.functionCall.args ?? {},
          ...(part.thoughtSignature ? { thoughtSignature: part.thoughtSignature } : {}),
        };
      }
    }
  }
  yield { type: "done" };
}
