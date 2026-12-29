import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import {
  approveTask,
  type GlobalTask,
  globalTaskKeys,
  holdTask,
  replyToTask,
} from "@/lib/globalTasksApi";

/** Opens the session stopped on a task's permission prompt, where its card answers it. */
function ReviewApproval({
  taskId,
  sessionId,
  inline,
}: {
  taskId: string;
  sessionId: string;
  inline: boolean;
}) {
  const navigate = useNavigate();
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  return (
    <div
      className={cn("flex items-center gap-2", inline ? "shrink-0 justify-end" : "mt-1.5")}
      data-testid={`answer-${taskId}`}
      onClick={stop}
      onKeyDown={stop}
    >
      <Button
        size="xs"
        className="bg-pink-600 text-white hover:bg-pink-700"
        componentId="global-tasks.review-approval"
        onClick={() => navigate(`/c/${encodeURIComponent(sessionId)}`)}
      >
        Review
      </Button>
    </div>
  );
}

/** Approve, Hold or Reply, written to the task's ticket without leaving the list. */
export function AnswerInPlace({ task, inline = false }: { task: GlobalTask; inline?: boolean }) {
  if (task.ask == null && task.approval)
    return <ReviewApproval taskId={task.id} sessionId={task.approval.session_id} inline={inline} />;
  return <AnswerOnTicket task={task} inline={inline} />;
}

function AnswerOnTicket({ task, inline }: { task: GlobalTask; inline: boolean }) {
  const queryClient = useQueryClient();
  const [replying, setReplying] = useState(false);
  const [text, setText] = useState("");
  const answer = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  // A question is answered with a reply (or one of its offered choices), never approved.
  const isQuestion = task.ask?.reason === "question";
  const choices = isQuestion ? (task.ask?.options ?? []) : [];
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();

  return (
    // The row opens the task; clicks on its answers stay here. Inline, it sits to the
    // question's right in a list row, and a reply drops to its own line under the row's
    // text so the title and question stay readable; otherwise below it, as in a card.
    <div
      className={cn(
        "flex flex-wrap items-center gap-2",
        !inline
          ? "mt-1.5"
          : replying
            ? "order-last basis-full pl-7"
            : "max-w-[60%] shrink-0 justify-end",
      )}
      data-testid={`answer-${task.id}`}
      onClick={stop}
      onKeyDown={stop}
    >
      {!isQuestion && (
        <>
          <Button
            size="xs"
            className="bg-pink-600 text-white hover:bg-pink-700"
            componentId="global-tasks.approve"
            disabled={answer.isPending}
            onClick={() => answer.mutate(() => approveTask(task))}
          >
            Approve
          </Button>
          <Button
            size="xs"
            variant="outline"
            componentId="global-tasks.hold"
            disabled={answer.isPending}
            onClick={() => answer.mutate(() => holdTask(task))}
          >
            Hold
          </Button>
        </>
      )}
      {choices.map((choice) => (
        <Button
          key={choice}
          size="xs"
          variant="outline"
          // A choice can be a whole sentence: it wraps inside the list rather than running
          // past the panel's edge.
          className="h-auto min-h-6 max-w-full py-0.5 text-left break-words whitespace-normal"
          componentId="global-tasks.choice"
          disabled={answer.isPending}
          onClick={() => answer.mutate(() => replyToTask(task, choice))}
        >
          {choice}
        </Button>
      ))}
      {!replying ? (
        <Button
          size="xs"
          variant="outline"
          componentId="global-tasks.reply"
          disabled={answer.isPending}
          onClick={() => setReplying(true)}
        >
          Reply
        </Button>
      ) : (
        <form
          className="flex flex-1 items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!text.trim()) return;
            answer.mutate(() => replyToTask(task, text.trim()));
          }}
        >
          <input
            autoFocus
            value={text}
            aria-label={`Reply to ${task.title}`}
            className="h-7 min-w-0 flex-1 rounded-md border border-input bg-background px-2 text-sm"
            onChange={(event) => setText(event.target.value)}
          />
          <Button
            size="xs"
            type="submit"
            componentId="global-tasks.reply.send"
            disabled={answer.isPending || !text.trim()}
          >
            Send
          </Button>
        </form>
      )}
      {answer.error && (
        <span role="alert" className="text-xs text-destructive">
          {answer.error instanceof Error ? answer.error.message : "Couldn't answer"}
        </span>
      )}
    </div>
  );
}
