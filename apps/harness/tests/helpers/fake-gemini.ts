import type { GoogleGenAI } from "@google/genai";

/**
 * Each entry of a `text` array is one chunk. All function calls arrive in one chunk after the
 * text, because Gemini tends to batch them at the end of a turn.
 */
export interface FakeTurn {
  text?: string | string[];
  functionCalls?: Array<{
    name: string;
    args?: Record<string, unknown>;
    thoughtSignature?: string;
  }>;
  error?: string;
}

export interface FakeGeminiHandle {
  client: GoogleGenAI;
  calls: Array<{ model: string; contents: unknown; config: unknown }>;
}

interface StreamChunk {
  candidates: Array<{
    content: {
      parts: Array<
        | { text: string }
        | {
            functionCall: { name: string; args: Record<string, unknown> };
            thoughtSignature?: string;
          }
      >;
    };
  }>;
}

function* toChunks(turn: FakeTurn): Generator<StreamChunk> {
  if (turn.text !== undefined) {
    const parts = typeof turn.text === "string" ? [turn.text] : turn.text;
    for (const t of parts) {
      if (!t) continue;
      yield { candidates: [{ content: { parts: [{ text: t }] } }] };
    }
  }
  if (turn.functionCalls && turn.functionCalls.length > 0) {
    yield {
      candidates: [
        {
          content: {
            parts: turn.functionCalls.map((fc) => ({
              functionCall: { name: fc.name, args: fc.args ?? {} },
              ...(fc.thoughtSignature ? { thoughtSignature: fc.thoughtSignature } : {}),
            })),
          },
        },
      ],
    };
  }
}

function toAsyncIterable(turn: FakeTurn): AsyncIterable<StreamChunk> {
  const buffered = Array.from(toChunks(turn));
  return {
    async *[Symbol.asyncIterator]() {
      for (const c of buffered) yield c;
    },
  };
}

export function makeFakeGeminiClient(opts: { turns: FakeTurn[] }): FakeGeminiHandle {
  const remaining = [...opts.turns];
  const calls: FakeGeminiHandle["calls"] = [];

  const fake = {
    models: {
      async generateContentStream(params: {
        model: string;
        contents: unknown;
        config?: unknown;
      }): Promise<AsyncIterable<StreamChunk>> {
        calls.push({ model: params.model, contents: params.contents, config: params.config });
        const turn = remaining.shift();
        if (!turn) {
          throw new Error(
            "fake Gemini ran out of scripted turns — expected fewer generateContentStream calls",
          );
        }
        if (turn.error) throw new Error(turn.error);
        return toAsyncIterable(turn);
      },
    },
  };

  return { client: fake as unknown as GoogleGenAI, calls };
}
