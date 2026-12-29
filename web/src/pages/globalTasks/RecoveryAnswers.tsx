import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { answerRecoveryAsk, globalTaskKeys, type RecoveryAsk } from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";

/**
 * A stalled task's answers, in place on its row. The server runs the answer for every task
 * the ask covers, so the other rows it names clear with this one.
 */
export function RecoveryAnswers({ taskId, ask }: { taskId: string; ask: RecoveryAsk }) {
  const queryClient = useQueryClient();
  const answer = useMutation({
    mutationFn: (option: string) => answerRecoveryAsk(ask.id, option),
    // Answered or not, the list says where the tasks stand now.
    onSettled: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  // An action that fails brings the ask back with a new question, which gets new answers.
  const { reset } = answer;
  useEffect(() => reset(), [ask.question, reset]);
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  const sent = answer.isPending || answer.isSuccess;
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
          {ask.options.find((option) => option.id === answer.variables)?.label ?? "Answering"}…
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
      {answer.isError && (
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
