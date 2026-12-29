// One task opened from an agent chat's Tasks tab: what it is, who has it, its pull requests,
// its brief and its activity, with a comment box for the agent doing it.
import { type FormEvent, type ReactNode, useState } from "react";
import { Link } from "@/lib/routing";
import { ChevronLeftIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { TicketPriorityField } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useViewerId } from "@/hooks/useViewerId";
import {
  canEditBoard,
  canManageShares,
  commentOnTicket,
  factoryKeys,
  getFactorySettings,
  type FactoryStage,
  getTicket,
  type ProjectIdentity,
  type Ticket,
} from "@/lib/factoryApi";
import { factoryIdentitiesOptions } from "@/lib/factoryIdentityQueries";
import {
  getTaskMilestones,
  type TaskMilestones as TaskMilestonesData,
  taskMilestoneKeys,
} from "@/lib/globalTasksApi";
import { factoryTicketPath } from "@/lib/factoryTicketReferences";
import { FactoryAvatar } from "@/projectHome/FactoryAvatar";
import { FactoryTicketActivity } from "@/projectHome/FactoryTicketActivity";
import { FactoryTicketPullRequests } from "@/projectHome/FactoryTicketPullRequests";
import { TicketMarkdown } from "@/projectHome/FactoryTicketMarkdown";
import {
  apiRoleId,
  assigneeIsRole,
  personLabel,
  personName,
  TARGET_DATE_LABEL,
  ticketAssignee,
} from "@/projectHome/factoryTicketLabels";

import { formatTargetDate } from "./taskDates";
import { TaskMilestones } from "./TaskMilestones";

export { formatTargetDate };

const COMMENT_MAX_CHARS = 2000;

/** What a requester sees a task as: never a board stage, which is the agents' own workflow. */
export type TaskState = "In progress" | "Done" | "Canceled" | "Waiting on you" | "Stuck";

/**
 * A task's state. A task with milestones also reads from them: a question on one that's
 * the viewer's to answer is waiting on them, and a stalled one makes it stuck.
 */
export function taskState(
  ticket: Pick<Ticket, "ask" | "completed_at">,
  stage: FactoryStage | undefined,
  viewerId: string | null,
  milestones?: TaskMilestonesData,
): TaskState {
  if (viewerId !== null && ticket.ask != null && (ticket.ask.responders ?? []).includes(viewerId))
    return "Waiting on you";
  if (stage?.outcome === "cancelled") return "Canceled";
  if (stage?.is_complete || stage?.outcome === "done") return "Done";
  // Before the board's stages load, a recorded finish still reads as Done.
  if (!stage && ticket.completed_at) return "Done";
  if (milestones?.data.some((milestone) => milestone.needs_you)) return "Waiting on you";
  if (milestones?.progress?.state === "stuck") return "Stuck";
  return "In progress";
}

/** The role a ticket's assignee label names, or its raw value when no role matches. */
function assigneeName(ticket: Ticket, roles: readonly ProjectIdentity[]) {
  const label = ticketAssignee(ticket.labels);
  if (!label) return null;
  const role = roles.find((candidate) => assigneeIsRole(label, candidate));
  return role
    ? { name: role.name, colorKey: apiRoleId(role.id) }
    : { name: label.value, colorKey: label.value };
}

function formatDay(epochSeconds: number | null | undefined): string | null {
  if (!epochSeconds) return null;
  return new Date(epochSeconds * 1000).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="flex min-w-0 items-center gap-1.5">{children}</dd>
    </div>
  );
}

function Person({
  userId,
  viewerId,
  suffix,
}: {
  userId: string;
  viewerId: string | null;
  /** Follows the name with no gap, e.g. ", Dec 29". */
  suffix?: ReactNode;
}) {
  return (
    <>
      <FactoryAvatar name={personName(userId)} colorKey={userId} />
      <span className="truncate">
        <span title={userId}>{personLabel(userId, viewerId)}</span>
        {suffix}
      </span>
    </>
  );
}

export function TaskDetail({
  projectId,
  ticketId,
  onBack,
}: {
  projectId: string;
  ticketId: string;
  /** Back to the task list. */
  onBack: () => void;
}) {
  const viewerId = useViewerId();
  const ticketQuery = useQuery({
    queryKey: factoryKeys.ticket(projectId, ticketId),
    queryFn: () => getTicket(projectId, ticketId),
  });
  const settings = useQuery({
    queryKey: factoryKeys.settings(projectId),
    queryFn: () => getFactorySettings(projectId),
  });
  const identities = useQuery(factoryIdentitiesOptions(projectId));
  const milestones = useQuery({
    queryKey: taskMilestoneKeys.task(projectId, ticketId),
    queryFn: ({ signal }) => getTaskMilestones(projectId, ticketId, signal),
  });
  const ticket = ticketQuery.data;
  const back = (
    <button
      type="button"
      onClick={onBack}
      className="inline-flex items-center gap-0.5 self-start text-sm text-muted-foreground hover:text-foreground"
    >
      <ChevronLeftIcon className="size-4" aria-hidden="true" />
      Tasks
    </button>
  );
  if (!ticket) {
    return (
      <div data-testid="task-detail" className="flex flex-col gap-3 p-4">
        {back}
        {ticketQuery.isError ? (
          <div role="alert" className="text-sm text-muted-foreground">
            Couldn’t load this task.
            <Button variant="ghost" size="xs" onClick={() => void ticketQuery.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )}
      </div>
    );
  }
  const level = settings.data?.permission_level ?? 0;
  const roles = identities.data?.data ?? [];
  const assignee = assigneeName(ticket, roles);
  const stage = settings.data?.stages.stages.find((it) => it.id === ticket.stage_id);
  const state = taskState(ticket, stage, viewerId, milestones.data);
  const requestedOn = formatDay(ticket.created_at);
  const target = ticket.labels.find((label) => label.key === TARGET_DATE_LABEL)?.value?.trim();
  const reference = ticket.number ? `T-${ticket.number}` : null;
  return (
    <div data-testid="task-detail" className="flex min-w-0 flex-col gap-4 p-4">
      {back}
      <h2 className="text-lg leading-snug font-semibold">
        {reference && <span className="mr-1.5 text-muted-foreground">{reference}</span>}
        {ticket.title}
      </h2>
      <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        <DetailRow label="State">
          {state === "Waiting on you" ? (
            <span
              data-testid="task-detail-state"
              className="rounded-full bg-brand-accent/15 px-2 py-0.5 text-xs font-medium text-brand-accent"
            >
              Waiting on you
            </span>
          ) : (
            <span data-testid="task-detail-state">{state}</span>
          )}
        </DetailRow>
        <DetailRow label="Priority">
          <TicketPriorityField projectId={projectId} ticket={ticket} level={level} />
        </DetailRow>
        <DetailRow label="Assignee">
          {assignee ? (
            <>
              <FactoryAvatar name={assignee.name} colorKey={assignee.colorKey} />
              <span data-testid="task-detail-assignee" className="truncate">
                {assignee.name}
              </span>
            </>
          ) : (
            <span className="text-muted-foreground">Unassigned</span>
          )}
        </DetailRow>
        {ticket.owner_id && (
          <DetailRow label="Escalates to">
            <Person userId={ticket.owner_id} viewerId={viewerId} />
          </DetailRow>
        )}
        {ticket.requested_by && (
          <DetailRow label="Requested by">
            <Person
              userId={ticket.requested_by}
              viewerId={viewerId}
              suffix={
                requestedOn && (
                  <span data-testid="task-detail-requested-on" className="text-muted-foreground">
                    , {requestedOn}
                  </span>
                )
              }
            />
          </DetailRow>
        )}
        {target && (
          <DetailRow label="Target">
            <span data-testid="task-detail-target">{formatTargetDate(target)}</span>
          </DetailRow>
        )}
      </dl>
      <FactoryTicketPullRequests projectId={projectId} ticketId={ticketId} />
      <TaskMilestones projectId={projectId} ticketId={ticketId} canEdit={canEditBoard(level)} />
      {(ticket.description.trim() || ticket.latest_update) && (
        <section aria-label="Brief" className="flex flex-col gap-1.5 text-sm">
          <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Brief
          </h3>
          {ticket.description.trim() && (
            <TicketMarkdown projectId={projectId}>{ticket.description}</TicketMarkdown>
          )}
          {ticket.latest_update && (
            <p data-testid="task-detail-now">
              <strong className="font-semibold">Now:</strong> {ticket.latest_update}
              {formatDay(ticket.updated_at) && (
                <span className="text-muted-foreground"> · {formatDay(ticket.updated_at)}</span>
              )}
            </p>
          )}
        </section>
      )}
      {/* The activity brings its own heading. */}
      <div className="min-w-0">
        <FactoryTicketActivity
          projectId={projectId}
          ticketId={ticketId}
          lastPosition={ticket.last_position}
          firstUnreadPosition={null}
          viewerId={viewerId}
        />
      </div>
      {canEditBoard(level) && (
        <TaskComment projectId={projectId} ticketId={ticketId} assignee={assignee?.name ?? null} />
      )}
      {/* Raw work sessions are for debugging; requesters read the activity above. */}
      {canManageShares(level) && reference && (
        <Link
          data-testid="task-detail-sessions"
          to={factoryTicketPath(projectId, reference)}
          className="self-start text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
        >
          Sessions <span className="text-xs">(Managers)</span>
        </Link>
      )}
    </div>
  );
}

function TaskComment({
  projectId,
  ticketId,
  assignee,
}: {
  projectId: string;
  ticketId: string;
  assignee: string | null;
}) {
  const [text, setText] = useState("");
  const client = useQueryClient();
  const comment = useMutation({
    mutationFn: (sent: string) => commentOnTicket(projectId, ticketId, sent),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      void client.invalidateQueries({ queryKey: factoryKeys.board(projectId) });
    },
  });
  const sendable = text.trim().length > 0 && text.length <= COMMENT_MAX_CHARS;
  function post(event: FormEvent) {
    event.preventDefault();
    if (sendable && !comment.isPending) comment.mutate(text.trim());
  }
  return (
    <form onSubmit={post} className="flex flex-col gap-2">
      <Textarea
        aria-label="Comment"
        placeholder={assignee ? `Add a comment for ${assignee}…` : "Add a comment…"}
        value={text}
        maxLength={COMMENT_MAX_CHARS}
        rows={2}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }}
      />
      <div className="flex items-center justify-end gap-2">
        {comment.isError && (
          <p role="alert" className="mr-auto text-sm text-destructive">
            Couldn’t post the comment.
          </p>
        )}
        <Button type="submit" size="sm" disabled={!sendable || comment.isPending}>
          {comment.isPending ? "Posting…" : "Comment"}
        </Button>
      </div>
    </form>
  );
}
