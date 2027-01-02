// Inline confirmation for a completed `memory_write` tool call: shows the private scope,
// target path, and a one-click Undo button right at the point of change in the conversation.
// Undo state persists across agent switches and reloads via local markers plus server checks.
import { useEffect, useState } from "react";
import { BookmarkCheckIcon, Undo2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { authenticatedFetch } from "@/lib/identity";
import {
  dedupeMemoryWriteCards,
  normalizeMemoryPath,
  parseMemoryWriteResult,
  type MemoryWriteUndoDetails,
} from "@/lib/memoryWrite";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export { dedupeMemoryWriteCards, parseMemoryWriteResult, type MemoryWriteUndoDetails };

type UndoStatus = "saved" | "pending" | "undone" | "error";

const UNDONE_STORAGE_KEY = "omnigent:memory-write-undone:v1";
const MAX_STORED_UNDO_KEYS = 200;

interface MemoryWriteUndoEvent {
  path: string;
  content: string | null;
  status: "pending" | "undone" | "saved";
  deleted?: boolean;
}

const undoListeners = new Set<(event: MemoryWriteUndoEvent) => void>();
const inFlightUndoKeys = new Set<string>();
const inFlightUndoPaths = new Set<string>();

function notifyMemoryWriteUndoState(event: MemoryWriteUndoEvent): void {
  for (const listener of undoListeners) listener(event);
}

function makeUndoKey(callId: string | undefined, path: string): string {
  return callId ? `call:${callId}` : `path:${normalizeMemoryPath(path)}`;
}

function isUndoInFlight(undoKey: string | null, path: string): boolean {
  if (undoKey && inFlightUndoKeys.has(undoKey)) return true;
  const normalized = normalizeMemoryPath(path);
  return Boolean(normalized) && inFlightUndoPaths.has(normalized);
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
  const path = details?.path ?? "";
  const undoKey = details ? makeUndoKey(callId, details.path) : null;
  const [status, setStatus] = useState<UndoStatus>(() => {
    if (undoKey && hasPersistedUndo(undoKey)) return "undone";
    if (hasDetails && isUndoInFlight(undoKey, path)) return "pending";
    return "saved";
  });

  const content = details?.content ?? null;
  const description = details?.description ?? null;
  const existed = details?.existed ?? false;
  const previousContent = details?.previousContent ?? null;
  const previousDescription = details?.previousDescription ?? null;
  const restoresPrevious = existed && previousContent !== null;

  useEffect(() => {
    if (!hasDetails) return;
    if (undoKey && hasPersistedUndo(undoKey)) {
      setStatus("undone");
      return;
    }
    if (isUndoInFlight(undoKey, path)) {
      setStatus((prev) => (prev === "undone" ? "undone" : "pending"));
    }
  }, [hasDetails, path, undoKey]);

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
    const normalizedPath = normalizeMemoryPath(path);
    const onUndoEvent = (event: MemoryWriteUndoEvent) => {
      if (normalizeMemoryPath(event.path) !== normalizedPath) return;
      const sameContent =
        (event.content ?? "").trim() === (content ?? "").trim() || !event.content || !content;
      if (!event.deleted && !sameContent) return;
      if (event.status === "pending") {
        setStatus((prev) => (prev === "undone" ? "undone" : "pending"));
        return;
      }
      if (event.status === "undone") {
        if (undoKey) persistUndo(undoKey);
        setStatus("undone");
        return;
      }
      setStatus((prev) => (prev === "pending" ? "saved" : prev));
    };
    undoListeners.add(onUndoEvent);
    return () => {
      undoListeners.delete(onUndoEvent);
    };
  }, [content, hasDetails, path, undoKey]);

  if (!details) return null;

  const handleUndo = async () => {
    const deleted = !restoresPrevious;
    const normalizedPath = normalizeMemoryPath(path);
    if (undoKey) inFlightUndoKeys.add(undoKey);
    if (normalizedPath) inFlightUndoPaths.add(normalizedPath);
    setStatus("pending");
    notifyMemoryWriteUndoState({ path, content, status: "pending", deleted });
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
      const alreadyDeleted = deleted && response.status === 404;
      if (!response.ok && !alreadyDeleted) {
        notifyMemoryWriteUndoState({ path, content, status: "saved", deleted });
        setStatus("error");
        return;
      }
      if (undoKey) persistUndo(undoKey);
      setStatus("undone");
      notifyMemoryWriteUndoState({ path, content, status: "undone", deleted });
    } catch {
      notifyMemoryWriteUndoState({ path, content, status: "saved", deleted });
      setStatus("error");
    } finally {
      if (undoKey) inFlightUndoKeys.delete(undoKey);
      if (normalizedPath) inFlightUndoPaths.delete(normalizedPath);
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
