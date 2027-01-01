// A shared-memory write an agent's chat is waiting on: the fact, and the person's two choices.
// The card loads the text by id and never trusts text in the reply. The data calls come in as
// props, so the card stays independent of the agent API module.
import { useMutation, useQuery } from "@tanstack/react-query";
import { BookmarkIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export interface MemorySaveFence {
  agentId: string;
  saveId: string;
}

export type MemorySaveChoice = "everyone" | "mine";

export interface MemorySaveDetail {
  path: string;
  text: string;
}

/** The two calls the card makes; the caller supplies them from its agent API. */
export interface MemorySaveApi {
  load: (agentId: string, saveId: string) => Promise<MemorySaveDetail>;
  answer: (
    agentId: string,
    saveId: string,
    choice: MemorySaveChoice,
  ) => Promise<{ choice: MemorySaveChoice }>;
}

const DONE_LABEL: Record<MemorySaveChoice, string> = {
  everyone: "Saved for everyone",
  mine: "Kept in your own memory",
};

/** Phone buttons meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

export function MemorySaveCard({ fence, api }: { fence: MemorySaveFence; api: MemorySaveApi }) {
  const { agentId, saveId } = fence;
  const save = useQuery({
    queryKey: ["omni-agents", agentId, "memory-saves", saveId],
    queryFn: () => api.load(agentId, saveId),
    staleTime: Infinity,
  });
  const answer = useMutation({
    mutationFn: (choice: MemorySaveChoice) => api.answer(agentId, saveId, choice),
  });
  const done = answer.data?.choice;
  return (
    <section
      aria-label="Memory save"
      data-testid="memory-save-card"
      className={cn(
        "not-prose my-1 flex flex-col gap-1.5 rounded-md border border-border bg-muted/30 px-3 py-2 text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex items-start gap-1.5">
        <BookmarkIcon className="mt-0.5 size-3.5 shrink-0 text-brand-accent" aria-hidden />
        <span className="min-w-0 font-medium">Save this for everyone on the agent?</span>
      </div>
      {save.data && (
        <>
          <code className="min-w-0 pl-5 text-xs break-all text-muted-foreground">
            {save.data.path}
          </code>
          <p className="m-0 min-w-0 pl-5 whitespace-pre-wrap">{save.data.text}</p>
        </>
      )}
      {done ? (
        <p className="m-0 pl-5 text-muted-foreground" role="status">
          {DONE_LABEL[done]}
        </p>
      ) : save.isError ? (
        <p className="m-0 pl-5 text-muted-foreground" role="status">
          No longer waiting.
        </p>
      ) : (
        save.data && (
          <div className="flex flex-wrap gap-2 pl-5">
            <Button
              size="sm"
              className={TOUCH_TARGET_CLASS}
              disabled={answer.isPending}
              onClick={() => answer.mutate("everyone")}
            >
              Save for everyone
            </Button>
            <Button
              size="sm"
              variant="outline"
              className={TOUCH_TARGET_CLASS}
              disabled={answer.isPending}
              onClick={() => answer.mutate("mine")}
            >
              Keep it mine
            </Button>
          </div>
        )
      )}
      {answer.isError && (
        <p className="m-0 pl-5 text-destructive" role="alert">
          Couldn&apos;t save it. Try again.
        </p>
      )}
    </section>
  );
}
