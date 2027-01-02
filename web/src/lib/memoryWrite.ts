// Pure parsing and deduplication helpers for completed `memory_write` tool calls.
// Shared between `renderItems` (cross-bubble turn deduplication) and `MemoryWriteUndoCard`.

export interface MemoryWriteUndoDetails {
  path: string;
  content: string | null;
  description: string | null;
  existed: boolean;
  previousContent: string | null;
  previousDescription: string | null;
}

const MEMORY_WRITE_TOOL_NAMES = new Set(["memory_write", "mcp__omnigent__memory_write"]);

export function isMemoryWriteToolName(name: string): boolean {
  return MEMORY_WRITE_TOOL_NAMES.has(name);
}

/** Normalize a memory path so leading/trailing slash differences compare equal. */
export function normalizeMemoryPath(path: string): string {
  return path.trim().replace(/^\/+|\/+$/g, "");
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      return null;
    }
  }
  return null;
}

/** Extract path, summary, and prior snapshot from a completed `memory_write` call. */
export function parseMemoryWriteResult(
  args: unknown,
  output: unknown,
): MemoryWriteUndoDetails | null {
  const out = asRecord(output);
  if (out && typeof out.error === "string") return null;
  const input = asRecord(args);
  const path =
    (typeof out?.path === "string" && out.path.trim()) ||
    (typeof input?.path === "string" && input.path.trim()) ||
    "";
  if (!path) return null;
  const content =
    typeof out?.content === "string"
      ? out.content
      : typeof input?.content === "string"
        ? input.content
        : null;
  const description =
    (typeof out?.description === "string" && out.description.trim()) ||
    (typeof input?.description === "string" && input.description.trim()) ||
    null;
  const existed = out?.existed === true;
  const previousContent = typeof out?.previous_content === "string" ? out.previous_content : null;
  const previousDescription =
    typeof out?.previous_description === "string" ? out.previous_description : null;
  return { path, content, description, existed, previousContent, previousDescription };
}

/**
 * Whether `next` represents the same saved private memory entry as `prev`
 * (normalized path plus identical content, or matching summary when content is omitted).
 */
export function isDuplicateMemoryWrite(
  prev: MemoryWriteUndoDetails,
  next: MemoryWriteUndoDetails,
): boolean {
  if (normalizeMemoryPath(prev.path) !== normalizeMemoryPath(next.path)) return false;
  const prevContent = (prev.content ?? "").trim();
  const nextContent = (next.content ?? "").trim();
  if (prevContent && nextContent) return prevContent === nextContent;
  const prevDesc = (prev.description ?? "").trim();
  const nextDesc = (next.description ?? "").trim();
  return prevDesc === nextDesc;
}

/**
 * Collapse duplicate completed `memory_write` cards in the same assistant turn.
 * Preserves the first occurrence so its pre-change snapshot remains intact for Undo.
 */
export function dedupeMemoryWriteCards<T>(
  items: readonly T[],
  getDetails: (item: T) => MemoryWriteUndoDetails | null,
): T[] {
  const seen: MemoryWriteUndoDetails[] = [];
  return items.filter((item) => {
    const details = getDetails(item);
    if (!details) return true;
    if (seen.some((prev) => isDuplicateMemoryWrite(prev, details))) return false;
    seen.push(details);
    return true;
  });
}
