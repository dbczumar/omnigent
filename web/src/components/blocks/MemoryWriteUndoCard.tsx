// Inline confirmation for a completed `memory_write` tool call: shows the private scope,
// target path, and a one-click Undo button right at the point of change in the conversation.
import { useState } from "react";
import { BookmarkCheckIcon, Undo2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { authenticatedFetch } from "@/lib/identity";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export interface MemoryWriteUndoDetails {
  path: string;
  description: string | null;
  existed: boolean;
  previousContent: string | null;
  previousDescription: string | null;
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
  const description =
    (typeof out?.description === "string" && out.description.trim()) ||
    (typeof input?.description === "string" && input.description.trim()) ||
    null;
  const existed = out?.existed === true;
  const previousContent = typeof out?.previous_content === "string" ? out.previous_content : null;
  const previousDescription =
    typeof out?.previous_description === "string" ? out.previous_description : null;
  return { path, description, existed, previousContent, previousDescription };
}

/** Phone buttons meet the 44px touch floor; desktop stays compact. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

export function MemoryWriteUndoCard({
  arguments: args,
  output,
}: {
  arguments: unknown;
  output: unknown;
}) {
  const details = parseMemoryWriteResult(args, output);
  const [status, setStatus] = useState<"saved" | "pending" | "undone" | "error">("saved");
  if (!details) return null;

  const { path, description, existed, previousContent, previousDescription } = details;
  const restoresPrevious = existed && previousContent !== null;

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
      setStatus("undone");
    } catch {
      setStatus("error");
    }
  };

  return (
    <section
      aria-label="Saved private memory"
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
            <span className="font-medium">Saved privately (only you)</span>
            <code className="text-xs break-all text-muted-foreground">{path}</code>
          </div>
          {description && (
            <p className="m-0 mt-0.5 text-xs text-muted-foreground">{description}</p>
          )}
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
