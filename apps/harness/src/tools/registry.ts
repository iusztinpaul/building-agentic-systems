import { bashTool } from "./bash";
import { editTool } from "./edit";
import { type AnyTool, type GeminiFunctionDeclaration, toGeminiTools } from "./gemini";
import { globTool } from "./glob";
import { grepTool } from "./grep";
import { readTool } from "./read";
import { taskTool } from "./task";
import { todoTool } from "./todo";
import { writeTool } from "./write";

export { type AnyTool, type GeminiFunctionDeclaration, toGeminiTools };

export const builtInTools: AnyTool[] = [
  bashTool,
  readTool,
  writeTool,
  editTool,
  globTool,
  grepTool,
  todoTool,
  taskTool,
];

export function createRegistry(tools: AnyTool[] = builtInTools): Map<string, AnyTool> {
  const reg = new Map<string, AnyTool>();
  for (const t of tools) reg.set(t.name, t);
  return reg;
}
