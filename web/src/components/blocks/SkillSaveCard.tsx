// Inline card for an Omni Agent skill change:
// - Immediate `sys_skill_write` saves render a calm non-blocking "Saved skill: <name>" card with
//   one-click Undo that persists across chat switches, reloads, and streaming remounts.
// - Held changes (`sys_skill_delete`, or task writes needing approval) render the person's two
//   choices loaded by id.
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Undo2Icon, WandSparklesIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/apiError";
import { DELETE_CONFIRMATIONS_QUERY_KEY } from "@/lib/deleteConfirmationsApi";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export interface SkillSaveFence {
  agentId: string;
  saveId: string;
  applied?: boolean;
  name?: string;
}

const SKILL_SAVE_TOOL_LEAVES = new Set(["sys_skill_write", "sys_skill_delete"]);
const SKILL_UNDONE_STORAGE_KEY = "omnigent:skill-save-undone:v1";
const MAX_STORED_SKILL_UNDOS = 200;

interface SkillUndoEvent {
  saveId: string;
  status: "pending" | "undone" | "saved";
}

const skillUndoListeners = new Set<(event: SkillUndoEvent) => void>();
const inFlightSkillUndoIds = new Set<string>();

function notifySkillUndo(event: SkillUndoEvent): void {
  for (const listener of skillUndoListeners) listener(event);
}

function readUndoneSkillSaves(): string[] {
  try {
    const raw = window.localStorage.getItem(SKILL_UNDONE_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

function hasPersistedSkillUndo(saveId: string): boolean {
  return readUndoneSkillSaves().includes(saveId);
}

function persistSkillUndo(saveId: string): void {
  try {
    const existing = readUndoneSkillSaves().filter((entry) => entry !== saveId);
    existing.push(saveId);
    window.localStorage.setItem(
      SKILL_UNDONE_STORAGE_KEY,
      JSON.stringify(existing.slice(-MAX_STORED_SKILL_UNDOS)),
    );
  } catch {
    // Storage may be unavailable in restricted contexts; server reconciliation covers reload.
  }
}

/** Whether a tool call name (with or without MCP prefix) can emit a skill save card. */
export function isSkillSaveToolName(name: string): boolean {
  const leaf = name.split("__").pop() ?? name;
  return SKILL_SAVE_TOOL_LEAVES.has(leaf);
}

function parseJson(value: string): unknown {
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

/** A tool result as an object, unwrapping JSON strings and MCP text-content arrays. */
export function asRecord(value: unknown, depth = 0): Record<string, unknown> | null {
  if (depth > 4 || value == null) return null;
  if (typeof value === "string") {
    const parsed = parseJson(value);
    return parsed === null ? null : asRecord(parsed, depth + 1);
  }
  // Claude harnesses store MCP tool results as content arrays ([{type:"text", text:"<json>"}]).
  if (Array.isArray(value)) {
    for (const entry of value) {
      if (
        entry &&
        typeof entry === "object" &&
        (entry as Record<string, unknown>).type === "text" &&
        typeof (entry as Record<string, unknown>).text === "string"
      ) {
        const unwrapped = asRecord((entry as Record<string, unknown>).text, depth + 1);
        if (unwrapped !== null) return unwrapped;
      }
    }
    return null;
  }
  if (typeof value === "object") {
    const rec = value as Record<string, unknown>;
    if ("card" in rec || "error" in rec) return rec;
    if (Array.isArray(rec.content)) return asRecord(rec.content, depth + 1);
    if (rec.result !== undefined) return asRecord(rec.result, depth + 1);
    if (rec.output !== undefined) return asRecord(rec.output, depth + 1);
    return rec;
  }
  return null;
}

/** Extract the skill-save reference from an `sys_skill_write`/`sys_skill_delete` result. */
export function parseSkillSaveCard(output: unknown): SkillSaveFence | null {
  const out = asRecord(output);
  if (!out || typeof out.error === "string") return null;
  const card = asRecord(out.card);
  if (!card || card.type !== "omni_skill_save") return null;
  const agentId = typeof card.agent === "string" ? card.agent.trim() : "";
  const saveId = typeof card.save === "string" ? card.save.trim() : "";
  if (!agentId || !saveId) return null;
  const fence: SkillSaveFence = { agentId, saveId };
  if (card.applied === true) {
    fence.applied = true;
  }
  if (typeof card.name === "string" && card.name.trim()) {
    fence.name = card.name.trim();
  }
  return fence;
}

export type SkillSaveChoice = "everyone" | "discard" | "undo";
export type SkillSaveOutcome = "saved" | "deleted" | "discarded" | "undone";

export interface SkillSaveDetail {
  name: string;
  description: string | null;
  instructions: string | null;
  action: "save" | "delete";
  applied?: boolean;
  can_undo?: boolean;
  files: string[];
  removed_files: string[];
  status?: SkillSaveOutcome;
}

/** The two calls the card makes; the caller supplies them from its agent API. */
export interface SkillSaveApi {
  load: (agentId: string, saveId: string) => Promise<SkillSaveDetail>;
  answer: (
    agentId: string,
    saveId: string,
    choice: SkillSaveChoice,
  ) => Promise<{ status: SkillSaveOutcome }>;
}

// Once answered, the heading says what happened instead of asking.
const DONE_HEADING: Record<SkillSaveOutcome, string> = {
  saved: "Skill saved for everyone",
  deleted: "Skill deleted for everyone",
  discarded: "Skill not saved",
  undone: "Undone",
};
const KEPT_HEADING = "Skill kept";
const GONE_HEADING = "No longer waiting";

/** Phone buttons meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

/** Whether the description only repeats the body, which the preview already shows. */
function sameText(description: string, instructions: string | null | undefined): boolean {
  const normalize = (text: string) => text.trim().replace(/\s+/g, " ");
  return instructions != null && normalize(description) === normalize(instructions);
}

export function SkillSaveCard({ fence, api }: { fence: SkillSaveFence; api: SkillSaveApi }) {
  const { agentId, saveId } = fence;
  const queryClient = useQueryClient();
  const queryKey = ["omni-agents", agentId, "skill-saves", saveId] as const;

  const [undoState, setUndoState] = useState<"saved" | "pending" | "undone">(() => {
    if (hasPersistedSkillUndo(saveId)) return "undone";
    if (inFlightSkillUndoIds.has(saveId)) return "pending";
    return "saved";
  });
  const [undoError, setUndoError] = useState<string | null>(null);

  useEffect(() => {
    setUndoError(null);
    if (hasPersistedSkillUndo(saveId)) {
      setUndoState("undone");
    } else if (inFlightSkillUndoIds.has(saveId)) {
      setUndoState("pending");
    } else {
      setUndoState("saved");
    }
  }, [saveId]);

  useEffect(() => {
    const listener = (event: SkillUndoEvent) => {
      if (event.saveId !== saveId) return;
      setUndoState(event.status);
      if (event.status === "undone") setUndoError(null);
    };
    skillUndoListeners.add(listener);
    return () => {
      skillUndoListeners.delete(listener);
    };
  }, [saveId]);

  const save = useQuery({
    queryKey,
    queryFn: () => api.load(agentId, saveId),
    // Lock settled states (answered held saves or undone immediate saves); refresh active saves.
    staleTime: (query) => {
      const data = query.state.data;
      if (!data?.status) return 0;
      if (data.applied && data.status === "saved") return 0;
      return Infinity;
    },
  });

  useEffect(() => {
    if (save.data?.status === "undone") {
      persistSkillUndo(saveId);
      setUndoState("undone");
    }
  }, [save.data?.status, saveId]);

  const answer = useMutation({
    mutationFn: (choice: SkillSaveChoice) => api.answer(agentId, saveId, choice),
    onSuccess: (result) => {
      // Persist the outcome in the shared query cache so switching chats and returning
      // never replays the stale pending card with active Save/Discard controls.
      queryClient.setQueryData<SkillSaveDetail>(queryKey, (prev) =>
        prev
          ? {
              ...prev,
              status: result.status,
              can_undo: result.status === "undone" ? false : prev.can_undo,
            }
          : prev,
      );
      // A held deletion is also listed under Needs you, which settles with this answer.
      void queryClient.invalidateQueries({ queryKey: DELETE_CONFIRMATIONS_QUERY_KEY });
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 404) {
        void queryClient.invalidateQueries({ queryKey });
      }
    },
  });

  const isImmediate = Boolean(fence.applied || save.data?.applied);

  if (isImmediate) {
    const skillName = save.data?.name ?? fence.name ?? "";
    const isUndone =
      undoState === "undone" ||
      save.data?.status === "undone" ||
      answer.data?.status === "undone" ||
      save.data?.can_undo === false;
    const isPending = undoState === "pending" && !isUndone;

    const handleUndo = async () => {
      if (isUndone || isPending || inFlightSkillUndoIds.has(saveId)) return;
      inFlightSkillUndoIds.add(saveId);
      setUndoError(null);
      setUndoState("pending");
      notifySkillUndo({ saveId, status: "pending" });
      try {
        await api.answer(agentId, saveId, "undo");
        persistSkillUndo(saveId);
        queryClient.setQueryData<SkillSaveDetail>(queryKey, (prev) =>
          prev ? { ...prev, status: "undone", can_undo: false } : prev,
        );
        void queryClient.invalidateQueries({
          queryKey: ["omni-agents", agentId, "skill-saves"],
          predicate: (query) => query.queryKey[3] !== saveId,
        });
        setUndoState("undone");
        notifySkillUndo({ saveId, status: "undone" });
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          persistSkillUndo(saveId);
          queryClient.setQueryData<SkillSaveDetail>(queryKey, (prev) =>
            prev ? { ...prev, status: "undone", can_undo: false } : prev,
          );
          setUndoState("undone");
          notifySkillUndo({ saveId, status: "undone" });
        } else {
          setUndoState("saved");
          notifySkillUndo({ saveId, status: "saved" });
          setUndoError(
            err instanceof ApiError && err.status === 403
              ? err.message
              : "Couldn't undo it. Try again.",
          );
        }
      } finally {
        inFlightSkillUndoIds.delete(saveId);
      }
    };

    return (
      <section
        aria-label="Saved skill"
        data-testid="skill-save-card"
        className={cn(
          "not-prose my-1 flex flex-col gap-1 rounded-md border border-border bg-muted/30 px-3 py-2 text-sm",
          TOOL_SURFACE_WIDTH_CLASS,
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <WandSparklesIcon className="size-3.5 shrink-0 text-brand-accent" aria-hidden />
            <span className="min-w-0 font-medium">
              Saved skill{skillName ? ": " : ""}
              {skillName && <code className="break-all text-xs font-normal">{skillName}</code>}
            </span>
          </div>
          {isUndone ? (
            <span className="text-xs text-muted-foreground" role="status">
              Undone
            </span>
          ) : (
            <Button
              size="sm"
              variant="outline"
              className={cn("h-7 gap-1 px-2 text-xs", TOUCH_TARGET_CLASS)}
              disabled={isPending}
              onClick={() => void handleUndo()}
            >
              <Undo2Icon className="size-3" aria-hidden />
              {isPending ? "Undoing..." : "Undo"}
            </Button>
          )}
        </div>
        {save.data?.description && (
          <p className="m-0 min-w-0 pl-5 text-xs text-muted-foreground">{save.data.description}</p>
        )}
        {undoError && (
          <p className="m-0 pl-5 text-xs text-destructive" role="alert">
            {undoError}
          </p>
        )}
      </section>
    );
  }

  // Held change (`sys_skill_delete`, or task write needing approval):
  // Answered here, or before a reload.
  const done = answer.data?.status ?? save.data?.status;
  const removing = save.data?.action === "delete";
  // A refusal (e.g. a task's ask the person may not share) says why; anything else is retryable.
  const refusal =
    answer.error instanceof ApiError && answer.error.status === 403 ? answer.error.message : null;
  // Answered meanwhile, e.g. in another tab.
  const gone = answer.error instanceof ApiError && answer.error.status === 404;
  const heading = done
    ? done === "discarded" && removing
      ? KEPT_HEADING
      : done === "undone" && removing
        ? GONE_HEADING
        : DONE_HEADING[done]
    : save.isError || gone
      ? GONE_HEADING
      : removing
        ? "Delete this skill for everyone on the agent?"
        : "Save this skill for everyone on the agent?";
  const files = save.data
    ? [...save.data.files, ...save.data.removed_files.map((path) => `${path} (removed)`)]
    : [];
  return (
    <section
      aria-label="Skill save"
      data-testid="skill-save-card"
      className={cn(
        "not-prose my-1 flex flex-col gap-1.5 rounded-md border border-border bg-muted/30 px-3 py-2 text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex items-start gap-1.5">
        <WandSparklesIcon className="mt-0.5 size-3.5 shrink-0 text-brand-accent" aria-hidden />
        <span
          className="min-w-0 font-medium"
          role={done || save.isError || gone ? "status" : undefined}
        >
          {heading}
        </span>
      </div>
      {save.data && (
        <div className="flex min-w-0 flex-col gap-1 pl-5">
          <code className="min-w-0 break-all text-xs">{save.data.name}</code>
          {save.data.description && !sameText(save.data.description, save.data.instructions) && (
            <p className="m-0 min-w-0">{save.data.description}</p>
          )}
          {save.data.instructions && (
            <pre className="m-0 max-h-40 min-w-0 overflow-auto rounded bg-background/60 p-2 text-xs whitespace-pre-wrap break-words text-muted-foreground">
              {save.data.instructions}
            </pre>
          )}
          {files.length > 0 && (
            <p className="m-0 min-w-0 text-xs break-all text-muted-foreground">
              Files: {files.join(", ")}
            </p>
          )}
        </div>
      )}
      {!done && !save.isError && !gone && save.data && (
        <div className="flex flex-wrap gap-2 pl-5">
          <Button
            size="sm"
            className={TOUCH_TARGET_CLASS}
            disabled={answer.isPending}
            onClick={() => answer.mutate("everyone")}
          >
            {removing ? "Delete for everyone" : "Save for everyone"}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className={TOUCH_TARGET_CLASS}
            disabled={answer.isPending}
            onClick={() => answer.mutate("discard")}
          >
            {removing ? "Keep it" : "Discard"}
          </Button>
        </div>
      )}
      {answer.isError && !gone && (
        <p className="m-0 pl-5 text-destructive" role="alert">
          {refusal ?? "Couldn't save it. Try again."}
        </p>
      )}
    </section>
  );
}
