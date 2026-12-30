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

/** "Don't ask again for <kind>": approve, and keep approving that scope for the person's later workers. */
function RememberButton({ kind, onClick }: { kind: string; onClick: () => void }) {
  return (
    <Button
      size="xs"
      className="mobile-hit-area mobile-touch-target max-w-full whitespace-normal text-left"
      variant="outline"
      componentId="global-tasks.remember-approval"
      onClick={onClick}
    >
      Don't ask again for {kind}
    </Button>
  );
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
  const answer = (action: "accept" | "decline", remember = false) => {
    if (!item) return;
    setAnswered(true);
    const { elicitationId, nativeDelivery } = item.elicitation;
    makeSubmit(item)(
      elicitationId,
      action,
      remember ? { remember: true } : undefined,
      withNativeDeliveryAttempt(nativeDelivery),
    );
  };
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  const review = (
    <Button
      size="xs"
      variant={answerable ? "outline" : "default"}
      className={cn(
        "mobile-hit-area mobile-touch-target",
        !answerable && "bg-primary text-primary-foreground hover:bg-primary/90",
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
            className="mobile-hit-area mobile-touch-target bg-primary text-primary-foreground hover:bg-primary/90"
            componentId="global-tasks.approve-approval"
            onClick={() => answer("accept")}
          >
            Approve
          </Button>
          <Button
            size="xs"
            className="mobile-hit-area mobile-touch-target"
            variant="outline"
            componentId="global-tasks.deny-approval"
            onClick={() => answer("decline")}
          >
            Deny
          </Button>
          {approval.remember_kind && (
            <RememberButton kind={approval.remember_kind} onClick={() => answer("accept", true)} />
          )}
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
    mutationFn: ({ action, remember }: { action: "accept" | "decline"; remember: boolean }) =>
      answerTaskPrompt(approval, action, { remember }),
    // Answered or not, the list says where the prompt stands now.
    onSettled: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  const send = (action: "accept" | "decline", remember = false) =>
    answer.mutate({ action, remember });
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
          {answer.variables?.action === "accept" ? "Approving…" : "Denying…"}
        </span>
      ) : (
        <>
          {pinned !== "decline" && (
            <Button
              size="xs"
              className="mobile-hit-area mobile-touch-target bg-primary text-primary-foreground hover:bg-primary/90"
              componentId="global-tasks.approve-approval"
              onClick={() => send("accept")}
            >
              Approve
            </Button>
          )}
          {pinned !== "accept" && (
            <Button
              size="xs"
              className="mobile-hit-area mobile-touch-target"
              variant="outline"
              componentId="global-tasks.deny-approval"
              onClick={() => send("decline")}
            >
              Deny
            </Button>
          )}
          {approval.remember_kind && pinned !== "decline" && (
            <RememberButton kind={approval.remember_kind} onClick={() => send("accept", true)} />
          )}
        </>
      )}
    </div>
  );
}

/** A task's answers, shown in its row's open Reply panel, written without leaving the list. */
export function AnswerInPlace({ task }: { task: GlobalTask }) {
  if (task.ask == null && task.approval?.through_agent)
    return <AnswerThroughAgent task={task} approval={task.approval} inline={false} />;
  if (task.ask == null && task.approval)
    return <AnswerApproval taskId={task.id} approval={task.approval} inline={false} />;
  return <AnswerOnTicket task={task} />;
}

/** One of a question's offered answers: a light pill, sent with one click. */
export const CHOICE_CLASS =
  "mobile-hit-area h-auto min-h-[26px] max-w-full rounded-full border border-primary/35 bg-primary/[0.06] px-[11px] py-0.5 text-left text-sm font-normal break-words whitespace-normal text-primary hover:bg-primary/10";
const PRIMARY_CLASS = "mobile-hit-area bg-primary text-primary-foreground hover:bg-primary/90";

function AnswerOnTicket({ task }: { task: GlobalTask }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  // A sign-off's change request is written only once asked for.
  const [writingChanges, setWritingChanges] = useState(false);
  const answer = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  // A question is answered with a reply (or one of its offered choices), never approved.
  const isQuestion = task.ask?.reason === "question";
  // A pull request's sign-off: the app records its current head, and changes take words.
  const isCommitSignOff = task.ask?.reason === "approved" || task.ask?.reason === "owner-ok";
  const offered = isQuestion ? (task.ask?.options ?? []) : [];
  const composing = isQuestion || !isCommitSignOff || writingChanges;
  const typed = text.trim();

  return (
    <div className="flex flex-col gap-2" data-testid={`answer-${task.id}`}>
      {!isQuestion && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="xs"
            className={PRIMARY_CLASS}
            componentId="global-tasks.approve"
            // A change request being written isn't dropped by a stray sign-off.
            disabled={answer.isPending || (isCommitSignOff && typed !== "")}
            onClick={() => answer.mutate(() => approveTask(task))}
          >
            {isCommitSignOff ? "Looks good, sign it off" : "Approve"}
          </Button>
          {isCommitSignOff ? (
            !writingChanges && (
              <Button
                size="xs"
                className="mobile-hit-area"
                variant="outline"
                componentId="global-tasks.request-changes"
                disabled={answer.isPending}
                onClick={() => setWritingChanges(true)}
              >
                I have changes
              </Button>
            )
          ) : (
            <Button
              size="xs"
              className="mobile-hit-area"
              variant="outline"
              componentId="global-tasks.hold"
              disabled={answer.isPending}
              onClick={() => answer.mutate(() => holdTask(task))}
            >
              Hold
            </Button>
          )}
        </div>
      )}
      {offered.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {offered.map((choice) => (
            <Button
              key={choice}
              size="xs"
              variant="ghost"
              className={CHOICE_CLASS}
              componentId="global-tasks.choice"
              disabled={answer.isPending}
              onClick={() => answer.mutate(() => replyToTask(task, choice))}
            >
              {choice}
            </Button>
          ))}
        </div>
      )}
      {composing && (
        <form
          className="flex items-center gap-2 rounded-lg border border-border bg-background py-1 pr-1 pl-2.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (!typed) return;
            answer.mutate(() => replyToTask(task, typed));
          }}
        >
          <input
            autoFocus={offered.length === 0}
            value={text}
            aria-label={`Reply to ${task.title}`}
            placeholder={
              offered.length > 0 ? "Something else…" : isQuestion ? "Type your answer…" : "Reply…"
            }
            className="h-7 min-w-0 flex-1 bg-transparent text-ui outline-none placeholder:text-muted-foreground"
            onChange={(event) => setText(event.target.value)}
          />
          <Button
            size="xs"
            className={PRIMARY_CLASS}
            type="submit"
            componentId="global-tasks.reply.send"
            disabled={answer.isPending || !typed}
          >
            Send
          </Button>
        </form>
      )}
      {answer.error && (
        <span role="alert" className="text-sm text-destructive">
          {answer.error instanceof Error ? answer.error.message : "Couldn't answer"}
        </span>
      )}
    </div>
  );
}
