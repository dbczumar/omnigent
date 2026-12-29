import { useMutation, useMutationState, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { answerRecoveryAsk, globalTaskKeys, type RecoveryAsk } from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";

/** One ask as raised: a failed action brings it back as a new one, with new answers. */
export function recoveryAskKey(ask: RecoveryAsk): string {
  return `${ask.id}\u0000${ask.raised_at}\u0000${ask.question}`;
}

/**
 * A stalled task's answers, in place on its row. The server runs the answer for every task
 * the ask covers, so every row it names shows it answered at once, not just the clicked one.
 * Key it by `recoveryAskKey`, so an ask raised again starts fresh.
 */
export function RecoveryAnswers({ taskId, ask }: { taskId: string; ask: RecoveryAsk }) {
  const queryClient = useQueryClient();
  const mutationKey = ["recovery-answer", recoveryAskKey(ask)];
  const answer = useMutation({
    mutationKey,
    mutationFn: (option: string) => answerRecoveryAsk(ask.id, option),
    // Answered or not, the list says where the tasks stand now.
    onSettled: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  // Any row's answer to this ask that went through, or is on its way.
  const sent = useMutationState({
    filters: { mutationKey, predicate: (mutation) => mutation.state.status !== "error" },
    select: (mutation) => ({
      option: mutation.state.variables as string,
      alreadyAnswered:
        (mutation.state.data as { alreadyAnswered?: boolean } | undefined)?.alreadyAnswered ===
        true,
    }),
  }).at(-1);
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  return (
    // The row opens the task; clicks on its answers stay here.
    <div
      className="mt-1.5 flex flex-wrap items-center gap-2"
      data-testid={`answer-${taskId}`}
      onClick={stop}
      onKeyDown={stop}
    >
      {sent ? (
        <span className="text-xs text-muted-foreground" data-testid={`answer-sending-${taskId}`}>
          {sent.alreadyAnswered
            ? "Already answered"
            : `${ask.options.find((option) => option.id === sent.option)?.label ?? "Answering"}…`}
        </span>
      ) : (
        ask.options.map((option, index) => (
          <Button
            key={option.id}
            size="xs"
            variant={index === 0 ? "default" : "outline"}
            className={cn(
              "mobile-touch-target",
              index === 0 && "bg-pink-600 text-white hover:bg-pink-700",
            )}
            componentId="global-tasks.recovery-answer"
            onClick={() => answer.mutate(option.id)}
          >
            {option.label}
          </Button>
        ))
      )}
      {answer.isError && !sent && (
        <span
          role="alert"
          className="text-xs text-destructive"
          data-testid={`answer-failure-${taskId}`}
        >
          Not sent.
        </span>
      )}
    </div>
  );
}
