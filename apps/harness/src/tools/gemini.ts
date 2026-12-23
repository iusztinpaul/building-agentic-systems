import { zodToJsonSchema } from "zod-to-json-schema";
import type { Tool } from "./types";

// biome-ignore lint/suspicious/noExplicitAny: tool registry is heterogeneous by design
export type AnyTool = Tool<any>;

export interface GeminiFunctionDeclaration {
  name: string;
  description: string;
  parametersJsonSchema: Record<string, unknown>;
}

/**
 * Uses the `jsonSchema7` target because the OpenAPI 3.0 target emits a boolean
 * `exclusiveMinimum`, which Gemini rejects.
 *
 * This module must not import a tool module. `client.ts` imports it, and `registry.ts` reaches
 * `client.ts` through `task.ts`. The import cycle would fail on Bun and Linux with "Cannot
 * access before initialization".
 */
export function toGeminiTools(
  tools: AnyTool[],
): Array<{ functionDeclarations: GeminiFunctionDeclaration[] }> {
  const functionDeclarations: GeminiFunctionDeclaration[] = tools.map((t) => ({
    name: t.name,
    description: t.description,
    parametersJsonSchema:
      t.parametersJsonSchema ??
      (zodToJsonSchema(t.schema, { target: "jsonSchema7" }) as Record<string, unknown>),
  }));
  return [{ functionDeclarations }];
}
