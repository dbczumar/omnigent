// A skill write an agent's chat is waiting on: the change, and the person's two choices. The card
// loads the change by id and never trusts text in the reply. The data calls come in as props, so
// the card stays independent of the agent API module.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { WandSparklesIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/apiError";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export interface SkillSaveFence {
  agentId: string;
  saveId: string;
}

const SKILL_SAVE_TOOL_LEAVES = new Set(["sys_skill_write", "sys_skill_delete"]);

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

function asRecord(value: unknown, depth = 0): Record<string, unknown> | null {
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

/** Extract the held skill-save reference from an `sys_skill_write`/`sys_skill_delete` result. */
export function parseSkillSaveCard(output: unknown): SkillSaveFence | null {
  const out = asRecord(output);
  if (!out || typeof out.error === "string") return null;
  const card = asRecord(out.card);
  if (!card || card.type !== "omni_skill_save") return null;
  const agentId = typeof card.agent === "string" ? card.agent.trim() : "";
  const saveId = typeof card.save === "string" ? card.save.trim() : "";
  if (!agentId || !saveId) return null;
  return { agentId, saveId };
}

export type SkillSaveChoice = "everyone" | "discard";
export type SkillSaveOutcome = "saved" | "deleted" | "discarded";

export interface SkillSaveDetail {
  name: string;
  description: string | null;
  instructions: string | null;
  action: "save" | "delete";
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
  const save = useQuery({
    queryKey,
    queryFn: () => api.load(agentId, saveId),
    // Keep unanswered saves fresh on remount (e.g. answered in another tab); lock once answered.
    staleTime: (query) => (query.state.data?.status ? Infinity : 0),
  });
  const answer = useMutation({
    mutationFn: (choice: SkillSaveChoice) => api.answer(agentId, saveId, choice),
    onSuccess: (result) => {
      // Persist the outcome in the shared query cache so switching chats and returning
      // never replays the stale pending card with active Save/Discard controls.
      queryClient.setQueryData<SkillSaveDetail>(queryKey, (prev) =>
        prev ? { ...prev, status: result.status } : prev,
      );
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 404) {
        void queryClient.invalidateQueries({ queryKey });
      }
    },
  });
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
