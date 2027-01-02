// Inline confirmation for a completed `memory_write` tool call: shows the private scope,
// target path, and a one-click Undo button right at the point of change in the conversation.
// Undo state persists across agent switches and reloads via local markers plus server checks.
import { useEffect, useState } from "react";
import { BookmarkCheckIcon, Undo2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { authenticatedFetch } from "@/lib/identity";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export interface MemoryWriteUndoDetails {
  path: string;
  content: string | null;
  description: string | null;
  existed: boolean;
  previousContent: string | null;
  previousDescription: string | null;
}

type UndoStatus = "saved" | "pending" | "undone" | "error";

const UNDONE_STORAGE_KEY = "omnigent:memory-write-undone:v1";
const MAX_STORED_UNDO_KEYS = 200;

interface MemoryWriteUndoEvent {
  path: string;
  content: string | null;
}

const undoListeners = new Set<(event: MemoryWriteUndoEvent) => void>();

function notifyMemoryWriteUndone(event: MemoryWriteUndoEvent): void {
  for (const listener of undoListeners) listener(event);
}

/**
 * Collapse duplicate completed `memory_write` cards in the same assistant turn
 * (same path and summary, with matching or omitted content). Preserves the first
 * occurrence so its pre-change snapshot remains intact for Undo.
 */
export function dedupeMemoryWriteCards<T>(
  items: readonly T[],
  getDetails: (item: T) => MemoryWriteUndoDetails | null,
): T[] {
  const seen: MemoryWriteUndoDetails[] = [];
  return items.filter((item) => {
    const details = getDetails(item);
    if (!details) return true;
    const path = details.path.trim();
    const desc = (details.description ?? "").trim();
    const content = (details.content ?? "").trim();
    const isDuplicate = seen.some((prev) => {
      if (prev.path.trim() !== path) return false;
      const prevDesc = (prev.description ?? "").trim();
      const prevContent = (prev.content ?? "").trim();
      if (prevDesc !== desc) return false;
      return prevContent === content || !prevContent || !content;
    });
    if (isDuplicate) return false;
    seen.push(details);
    return true;
  });
}

function makeUndoKey(callId: string | undefined, path: string): string {
  return callId ? `call:${callId}` : `path:${path}`;
}

function readUndoneKeys(): string[] {
  try {
    const raw = window.localStorage.getItem(UNDONE_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

function hasPersistedUndo(key: string): boolean {
  return readUndoneKeys().includes(key);
}

function persistUndo(key: string): void {
  try {
    const existing = readUndoneKeys().filter((entry) => entry !== key);
    existing.push(key);
    const trimmed = existing.slice(-MAX_STORED_UNDO_KEYS);
    window.localStorage.setItem(UNDONE_STORAGE_KEY, JSON.stringify(trimmed));
  } catch {
    // Storage may be unavailable in restricted contexts; server reconciliation still covers reload.
  }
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

/** Plain-language scope label for a private memory path, without exposing internal paths or IDs. */
export function memoryScopeLabel(path: string): string {
  const normalized = path.trim().replace(/^\/+/, "").toLowerCase();
  const segments = normalized.split("/").filter(Boolean);
  const last = segments[segments.length - 1] ?? "";
  if (
    last === "preferences" ||
    last === "preference" ||
    segments.includes("preferences") ||
    segments[0] === "user"
  ) {
    return "Private preference";
  }
  if (segments[0] === "feedback") return "Personal feedback";
  if (segments[0] === "projects") return "Project note";
  if (segments[0] === "reference") return "Saved reference";
  return "Private note";
}

/** Phone buttons meet the 44px touch floor; desktop stays compact. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

export function MemoryWriteUndoCard({
  callId,
  arguments: args,
  output,
}: {
  callId?: string;
  arguments: unknown;
  output: unknown;
}) {
  const details = parseMemoryWriteResult(args, output);
  const hasDetails = details !== null;
  const undoKey = details ? makeUndoKey(callId, details.path) : null;
  const [status, setStatus] = useState<UndoStatus>(() =>
    undoKey && hasPersistedUndo(undoKey) ? "undone" : "saved",
  );

  const path = details?.path ?? "";
  const content = details?.content ?? null;
  const description = details?.description ?? null;
  const existed = details?.existed ?? false;
  const previousContent = details?.previousContent ?? null;
  const previousDescription = details?.previousDescription ?? null;
  const restoresPrevious = existed && previousContent !== null;

  useEffect(() => {
    if (!hasDetails || status !== "saved") return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await authenticatedFetch(
          `/v1/memory/entry?${new URLSearchParams({ path })}`,
          {
            method: "GET",
            signal: controller.signal,
            retryRateLimited: false,
          },
        );
        if (controller.signal.aborted) return;
        if (!restoresPrevious && response.status === 404) {
          if (undoKey) persistUndo(undoKey);
          setStatus("undone");
          return;
        }
        if (restoresPrevious && response.ok) {
          const data = asRecord(await response.json());
          if (controller.signal.aborted || !data) return;
          const liveContent = typeof data.content === "string" ? data.content : null;
          const liveDescription = typeof data.description === "string" ? data.description : null;
          if (
            liveContent === previousContent &&
            liveDescription === previousDescription &&
            content !== previousContent
          ) {
            if (undoKey) persistUndo(undoKey);
            setStatus("undone");
          }
        }
      } catch {
        // Ignore aborts or transient errors; keep the card usable.
      }
    })();
    return () => {
      controller.abort();
    };
  }, [
    content,
    hasDetails,
    path,
    previousContent,
    previousDescription,
    restoresPrevious,
    status,
    undoKey,
  ]);

  useEffect(() => {
    if (!hasDetails) return;
    const onUndone = (event: MemoryWriteUndoEvent) => {
      if (event.path.trim() !== path.trim()) return;
      const sameContent =
        (event.content ?? "").trim() === (content ?? "").trim() || !event.content || !content;
      if (!sameContent) return;
      if (undoKey) persistUndo(undoKey);
      setStatus("undone");
    };
    undoListeners.add(onUndone);
    return () => {
      undoListeners.delete(onUndone);
    };
  }, [content, hasDetails, path, undoKey]);

  if (!details) return null;

  const handleUndo = async () => {
    setStatus("pending");
    try {
      const response = restoresPrevious
        ? await authenticatedFetch("/v1/memory/entry", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              path,
              content: previousContent,
              description: previousDescription,
            }),
            retryRateLimited: false,
          })
        : await authenticatedFetch(`/v1/memory/entry?${new URLSearchParams({ path })}`, {
            method: "DELETE",
            retryRateLimited: false,
          });
      if (!response.ok) {
        setStatus("error");
        return;
      }
      if (undoKey) persistUndo(undoKey);
      setStatus("undone");
      notifyMemoryWriteUndone({ path, content });
    } catch {
      setStatus("error");
    }
  };

  return (
    <section
      aria-label={status === "undone" ? "Undone private memory change" : "Saved private memory"}
      data-testid="memory-write-undo-card"
      className={cn(
        "not-prose my-1 flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/30 px-3 py-2 text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex min-w-0 flex-1 items-start gap-2">
        <BookmarkCheckIcon className="mt-0.5 size-4 shrink-0 text-brand-accent" aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span className="font-medium">
              {status === "undone" ? "Undone (private memory)" : "Saved privately (only you)"}
            </span>
            <span className="text-xs text-muted-foreground">{memoryScopeLabel(path)}</span>
          </div>
          {description && <p className="m-0 mt-0.5 text-xs text-muted-foreground">{description}</p>}
          {status === "undone" && (
            <p className="m-0 mt-1 text-xs text-muted-foreground" role="status">
              {restoresPrevious
                ? "Undone — restored previous private note."
                : "Undone — removed from your private memory."}
            </p>
          )}
          {status === "error" && (
            <p className="m-0 mt-1 text-xs text-destructive" role="alert">
              Couldn&apos;t undo this change. Try again.
            </p>
          )}
        </div>
      </div>
      {status !== "undone" && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          data-testid="memory-write-undo-button"
          className={cn("shrink-0 gap-1.5", TOUCH_TARGET_CLASS)}
          disabled={status === "pending"}
          onClick={() => void handleUndo()}
        >
          <Undo2Icon className="size-3.5" aria-hidden />
          {status === "pending" ? "Undoing…" : "Undo"}
        </Button>
      )}
    </section>
  );
}
