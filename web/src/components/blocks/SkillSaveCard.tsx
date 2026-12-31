// A skill write an Omni Agent's chat is waiting on: the change, and the person's two choices.
// Only that person can load or answer it; for anyone else, or once answered, the card says it
// isn't waiting. The card loads the change by id and never trusts text in the reply.
import { useMutation, useQuery } from "@tanstack/react-query";
import { WandSparklesIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/apiError";
import type { SkillSaveFence } from "@/lib/factoryFences";
import {
  answerOmniSkillSave,
  getOmniSkillSave,
  type OmniSkillSaveChoice,
} from "@/lib/omniAgentsApi";
import { retryTransientErrors } from "@/lib/queryRetry";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

// Once answered, the heading says what happened instead of asking.
const DONE_HEADING = {
  saved: "Skill saved for everyone",
  deleted: "Skill deleted for everyone",
  discarded: "Skill not saved",
} as const;
const KEPT_HEADING = "Skill kept";
const GONE_HEADING = "No longer waiting";

// The size="sm" buttons are 28px tall; phones get the app's 44px tap height.
const TOUCH_TARGET_CLASS = "max-md:h-11 max-md:px-4";

/** Whether the description only repeats the body, which the preview already shows. */
function sameText(description: string, instructions: string | null | undefined): boolean {
  const normalize = (text: string) => text.trim().replace(/\s+/g, " ");
  return instructions != null && normalize(description) === normalize(instructions);
}

export function SkillSaveCard({ fence }: { fence: SkillSaveFence }) {
  const { agentId, saveId } = fence;
  const save = useQuery({
    queryKey: ["omni-agents", agentId, "skill-saves", saveId],
    queryFn: () => getOmniSkillSave(agentId, saveId),
    retry: retryTransientErrors,
    staleTime: Infinity,
  });
  const answer = useMutation({
    mutationFn: (choice: OmniSkillSaveChoice) => answerOmniSkillSave(agentId, saveId, choice),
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
            <pre className="m-0 max-h-40 min-w-0 overflow-auto whitespace-pre-wrap break-words rounded bg-background/60 p-2 text-xs text-muted-foreground">
              {save.data.instructions}
            </pre>
          )}
          {files.length > 0 && (
            <p className="m-0 min-w-0 break-all text-xs text-muted-foreground">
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
