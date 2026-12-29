import { type Query, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import {
  pendingSnapshotRefetchDelayMs,
  useApprovalVerdicts,
} from "@/components/approvals/pendingApprovals";
import {
  isBinaryApprovalPrompt,
  withNativeDeliveryAttempt,
} from "@/components/blocks/ApprovalCard";
import { Button } from "@/components/ui/button";
import type { Conversation } from "@/hooks/useConversations";
import { collectInboxItems } from "@/lib/inbox";
import { isEditorLevel } from "@/lib/permissionsApi";
import { getSession } from "@/lib/sessionsApi";
import type { Session } from "@/lib/types";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import {
  answerTaskPrompt,
  approveTask,
  type GlobalTask,
  globalTaskKeys,
  holdTask,
  replyToTask,
  type TaskApproval,
} from "@/lib/globalTasksApi";

// The row isn't in a session list the updates stream patches, so its prompt is re-read.
const WAITING_PROMPT_REFETCH_MS = 15_000;
// Once answered, the row should clear as soon as the session lets the prompt go.
const ANSWERED_PROMPT_REFETCH_MS = 1_000;
const NO_ROW_FIELDS = { title: null, created_at: 0, updated_at: 0, labels: {} } as const;

/**
 * The waiting session's first pending prompt, read as the Inbox reads it so an answer here
 * and one on the session's own card update each other.
 */
function useWaitingPrompt(sessionId: string, promptKey: string, answered: boolean) {
  const snapshot = useQuery({
    queryKey: ["inbox-elicitations", sessionId, "task-row", promptKey],
    queryFn: () => getSession(sessionId),
    gcTime: 0,
    // A native harness takes the answer after the POST, so keep reading until it has.
    refetchInterval: (query: Query<Session>) =>
      answered
        ? ANSWERED_PROMPT_REFETCH_MS
        : query.state.data?.pendingElicitations?.some((event) => {
              const params = event.params as Record<string, unknown> | undefined;
              return params?.native_delivery !== undefined;
            })
          ? pendingSnapshotRefetchDelayMs(query.state.dataUpdateCount)
          : WAITING_PROMPT_REFETCH_MS,
  });
  const items = useMemo(() => {
    const data = snapshot.data;
    if (!data) return [];
    const row: Conversation = {
      ...NO_ROW_FIELDS,
      id: sessionId,
      permission_level: data.permissionLevel ?? null,
    };
    return collectInboxItems([{ row, pendingElicitations: data.pendingElicitations ?? [] }]);
  }, [sessionId, snapshot.data]);
  return { items, loaded: snapshot.data != null, version: snapshot.dataUpdatedAt };
}

/**
 * Approve and Deny for a task's permission prompt, delivered as the session's own card
 * delivers them. A prompt that needs more than yes or no opens the session instead.
 */
function AnswerApproval({
  taskId,
  approval,
  inline,
}: {
  taskId: string;
  approval: TaskApproval;
  inline: boolean;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [answered, setAnswered] = useState(false);
  const { items, loaded, version } = useWaitingPrompt(
    approval.session_id,
    approval.elicitation_id ?? approval.action,
    answered,
  );
  // Only the prompt the row names: a newer one in the session needs its own look first.
  const item = items.find(
    (candidate) => candidate.elicitation.elicitationId === approval.elicitation_id,
  );
  const { verdictFor, failureFor, makeSubmit } = useApprovalVerdicts(
    items,
    `${approval.session_id}:${version}`,
  );
  // The prompt the row names is gone from the session, so the row and the nav count follow.
  const cleared = loaded && (approval.elicitation_id ? item == null : items.length === 0);
  useEffect(() => {
    if (cleared) void queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
  }, [cleared, version, queryClient]);

  const verdict = item ? verdictFor(item) : undefined;
  const delivery = item?.elicitation.nativeDelivery;
  const sending = verdict != null || delivery?.state === "sending";
  const failure = item ? failureFor(item) : null;
  useEffect(() => {
    if (failure) setAnswered(false);
  }, [failure]);
  // As on the card: edit access answers, and an unconfirmed native delivery is retried there.
  const answerable =
    item != null &&
    isBinaryApprovalPrompt(item.elicitation) &&
    isEditorLevel(item.row.permission_level) &&
    failure?.reason !== "forbidden" &&
    (verdict != null || delivery?.state !== "unconfirmed");
  const answer = (action: "accept" | "decline") => {
    if (!item) return;
    setAnswered(true);
    const { elicitationId, nativeDelivery } = item.elicitation;
    makeSubmit(item)(elicitationId, action, undefined, withNativeDeliveryAttempt(nativeDelivery));
  };
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  const review = (
    <Button
      size="xs"
      variant={answerable ? "outline" : "default"}
      className={cn(
        "mobile-touch-target",
        !answerable && "bg-pink-600 text-white hover:bg-pink-700",
      )}
      componentId="global-tasks.review-approval"
      onClick={() => navigate(`/c/${encodeURIComponent(approval.session_id)}`)}
    >
      Review
    </Button>
  );
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2",
        inline ? "shrink-0 justify-end" : "mt-1.5",
      )}
      data-testid={`answer-${taskId}`}
      data-prompt-read={loaded || undefined}
      onClick={stop}
      onKeyDown={stop}
    >
      {failure && failure.reason !== "forbidden" && !sending && answerable && (
        <span className="text-xs text-destructive" data-testid={`answer-failure-${taskId}`}>
          {failure.reason === "offline" ? "Not sent. You're offline." : "Not sent."}
        </span>
      )}
      {answerable && sending ? (
        <span className="text-xs text-muted-foreground" data-testid={`answer-sending-${taskId}`}>
          {(verdict?.action ?? delivery?.action) === "accept" ? "Approving…" : "Denying…"}
        </span>
      ) : answerable ? (
        <>
          <Button
            size="xs"
            className="mobile-touch-target bg-pink-600 text-white hover:bg-pink-700"
            componentId="global-tasks.approve-approval"
            onClick={() => answer("accept")}
          >
            Approve
          </Button>
          <Button
            size="xs"
            className="mobile-touch-target"
            variant="outline"
            componentId="global-tasks.deny-approval"
            onClick={() => answer("decline")}
          >
            Deny
          </Button>
        </>
      ) : null}
      {review}
    </div>
  );
}

/**
 * Approve and Deny for a prompt the person answers through the agent: the worker runs as
 * the agent, so its session isn't theirs to open, and the row is the only place to answer.
 */
function AnswerThroughAgent({
  task,
  approval,
  inline,
}: {
  task: GlobalTask;
  approval: TaskApproval;
  inline: boolean;
}) {
  const queryClient = useQueryClient();
  const answer = useMutation({
    mutationFn: (action: "accept" | "decline") => answerTaskPrompt(approval, action),
    // Answered or not, the list says where the prompt stands now.
    onSettled: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  // A resend after an unconfirmed delivery must repeat the answer already sent.
  const pinned = approval.native_delivery_action ?? null;
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2",
        inline ? "shrink-0 justify-end" : "mt-1.5",
      )}
      data-testid={`answer-${task.id}`}
      onClick={stop}
      onKeyDown={stop}
    >
      {answer.isError && !answer.isPending && (
        <span className="text-xs text-destructive" data-testid={`answer-failure-${task.id}`}>
          Not sent.
        </span>
      )}
      {!approval.yes_no ? (
        <span className="text-xs text-muted-foreground">Needs more than approve or deny</span>
      ) : answer.isPending || answer.isSuccess ? (
        <span className="text-xs text-muted-foreground" data-testid={`answer-sending-${task.id}`}>
          {answer.variables === "accept" ? "Approving…" : "Denying…"}
        </span>
      ) : (
        <>
          {pinned !== "decline" && (
            <Button
              size="xs"
              className="mobile-touch-target bg-pink-600 text-white hover:bg-pink-700"
              componentId="global-tasks.approve-approval"
              onClick={() => answer.mutate("accept")}
            >
              Approve
            </Button>
          )}
          {pinned !== "accept" && (
            <Button
              size="xs"
              className="mobile-touch-target"
              variant="outline"
              componentId="global-tasks.deny-approval"
              onClick={() => answer.mutate("decline")}
            >
              Deny
            </Button>
          )}
        </>
      )}
    </div>
  );
}

/** Approve, Hold or Reply, written to the task's ticket without leaving the list. */
export function AnswerInPlace({
  task,
  inline = false,
  onOpenTask,
  onReplyingChange,
}: {
  task: GlobalTask;
  inline?: boolean;
  /** Opens the task, where a question with many or long answers is answered. */
  onOpenTask?: () => void;
  /** Told when a typed reply opens and closes, so the question above it can hold still. */
  onReplyingChange?: (replying: boolean) => void;
}) {
  if (task.ask == null && task.approval?.through_agent)
    return <AnswerThroughAgent task={task} approval={task.approval} inline={inline} />;
  if (task.ask == null && task.approval)
    return <AnswerApproval taskId={task.id} approval={task.approval} inline={inline} />;
  return (
    <AnswerOnTicket
      task={task}
      inline={inline}
      onOpenTask={onOpenTask}
      onReplyingChange={onReplyingChange}
    />
  );
}

/** At most this many offered answers show as buttons, and only when each is short. */
const MAX_LISTED_CHOICES = 2;
const MAX_LISTED_CHOICE_LENGTH = 24;

function AnswerOnTicket({
  task,
  inline,
  onOpenTask,
  onReplyingChange,
}: {
  task: GlobalTask;
  inline: boolean;
  onOpenTask?: () => void;
  onReplyingChange?: (replying: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [replying, setReplying] = useState(false);
  useEffect(() => {
    onReplyingChange?.(replying);
  }, [replying, onReplyingChange]);
  const [text, setText] = useState("");
  const answer = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  // A question is answered with a reply (or one of its offered choices), never approved.
  const isQuestion = task.ask?.reason === "question";
  // A pull request's sign-off: the app records its current head, and changes take words.
  const isCommitSignOff = task.ask?.reason === "approved" || task.ask?.reason === "owner-ok";
  const offered = isQuestion ? (task.ask?.options ?? []) : [];
  // More, or longer, answers than fit a row are picked in the task: Reply opens it.
  const fits =
    offered.length <= MAX_LISTED_CHOICES &&
    offered.every((choice) => choice.length <= MAX_LISTED_CHOICE_LENGTH);
  const choices = fits ? offered : [];
  const replyOpensTask = !fits && onOpenTask != null;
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
            className="mobile-touch-target bg-pink-600 text-white hover:bg-pink-700"
            componentId="global-tasks.approve"
            // A change request being written isn't dropped by a stray sign-off.
            disabled={answer.isPending || (isCommitSignOff && replying && text.trim() !== "")}
            onClick={() => answer.mutate(() => approveTask(task))}
          >
            {isCommitSignOff ? "Looks good, sign it off" : "Approve"}
          </Button>
          {isCommitSignOff ? (
            !replying && (
              <Button
                size="xs"
                className="mobile-touch-target"
                variant="outline"
                componentId="global-tasks.request-changes"
                disabled={answer.isPending}
                onClick={() => setReplying(true)}
              >
                I have changes
              </Button>
            )
          ) : (
            <Button
              size="xs"
              className="mobile-touch-target"
              variant="outline"
              componentId="global-tasks.hold"
              disabled={answer.isPending}
              onClick={() => answer.mutate(() => holdTask(task))}
            >
              Hold
            </Button>
          )}
        </>
      )}
      {choices.map((choice, index) => (
        <Button
          key={choice}
          size="xs"
          variant={index === 0 ? "default" : "outline"}
          className={cn(
            "mobile-touch-target h-auto min-h-6 max-w-full py-0.5 text-left break-words whitespace-normal",
            index === 0 && "bg-pink-600 text-white hover:bg-pink-700",
          )}
          componentId="global-tasks.choice"
          disabled={answer.isPending}
          onClick={() => answer.mutate(() => replyToTask(task, choice))}
        >
          {choice}
        </Button>
      ))}
      {isCommitSignOff && !replying ? null : !replying ? (
        <Button
          size="xs"
          className="mobile-touch-target"
          variant="outline"
          componentId="global-tasks.reply"
          disabled={answer.isPending}
          onClick={() => (replyOpensTask ? onOpenTask() : setReplying(true))}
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
            className="mobile-touch-target"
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
