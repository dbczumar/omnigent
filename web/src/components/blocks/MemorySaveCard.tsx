// A shared-memory write an Omni Agent's chat is waiting on: the fact, and the person's two
// choices. Only that person can load or answer it; for anyone else, or once answered, the card
// says it isn't waiting. The card loads the text by id and never trusts text in the reply.
import { useMutation, useQuery } from "@tanstack/react-query";
import { BookmarkIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { MemorySaveFence } from "@/lib/factoryFences";
import {
  answerOmniMemorySave,
  getOmniMemorySave,
  type OmniMemorySaveChoice,
} from "@/lib/omniAgentsApi";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";
import { retryTransientErrors } from "@/lib/queryRetry";

const DONE_LABEL: Record<OmniMemorySaveChoice, string> = {
  everyone: "Saved for everyone",
  mine: "Kept in your own memory",
};

export function MemorySaveCard({ fence }: { fence: MemorySaveFence }) {
  const { agentId, saveId } = fence;
  const save = useQuery({
    queryKey: ["omni-agents", agentId, "memory-saves", saveId],
    queryFn: () => getOmniMemorySave(agentId, saveId),
    retry: retryTransientErrors,
    staleTime: Infinity,
  });
  const answer = useMutation({
    mutationFn: (choice: OmniMemorySaveChoice) => answerOmniMemorySave(agentId, saveId, choice),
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
          <code className="min-w-0 break-all pl-5 text-xs text-muted-foreground">
            {save.data.path}
          </code>
          <p className="m-0 min-w-0 whitespace-pre-wrap pl-5">{save.data.text}</p>
        </>
      )}
      {done ? (
        <p className="m-0 pl-5 text-muted-foreground" role="status">
          {DONE_LABEL[done]}
        </p>
      ) : save.isError ? (
        <p className="m-0 pl-5 text-muted-foreground">No longer waiting.</p>
      ) : (
        save.data && (
          <div className="flex flex-wrap gap-2 pl-5">
            <Button size="sm" disabled={answer.isPending} onClick={() => answer.mutate("everyone")}>
              Save for everyone
            </Button>
            <Button
              size="sm"
              variant="outline"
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
