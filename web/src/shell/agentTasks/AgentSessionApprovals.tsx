import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { SquareTerminalIcon } from "lucide-react";

import {
  PendingApprovalCard,
  useApprovalVerdicts,
  usePendingApprovalItems,
} from "@/components/approvals/pendingApprovals";
import { Button } from "@/components/ui/button";
import type { Conversation } from "@/hooks/useConversations";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import { TERMINAL_PROMPT_BLOCKED_ON } from "@/lib/events";
import type { InboxItem } from "@/lib/inbox";
import { useNavigate } from "@/lib/routing";
import { sessionRoutingHostId, setSessionHost, setSessionParent } from "@/lib/sessionHost";
import { type SessionListWireItem, nullsToUndefined } from "@/lib/sessionListCache";
import { apiErrorFromResponse } from "@/lib/sessionsApi";

const NO_TASKS: GlobalTask[] = [];
const NO_ROWS: Conversation[] = [];

// These rows aren't in a session list the updates stream patches, so they are re-read instead.
const WAITING_SESSIONS_REFETCH_MS = 10_000;

/**
 * Every session of a project that waits on an approval and the viewer can read, whoever owns it.
 *
 * @param projectId - The agent's project id, e.g. `"p-agent"`.
 * @returns Session rows in the session list's shape.
 */
export async function fetchProjectWaitingSessions(projectId: string): Promise<Conversation[]> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/waiting-sessions`,
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { data: SessionListWireItem[] };
  return body.data.map((wire) => {
    // Stream-shaped rows carry explicit nulls; the list's rows leave those fields out.
    const row = nullsToUndefined(wire) as Conversation;
    // Route each session's snapshot read to its own host, as the session list does.
    setSessionHost(row.id, sessionRoutingHostId(row.host_id, row.labels));
    setSessionParent(row.id, row.parent_session_id, row.labels);
    return row;
  });
}

/**
 * The tool approvals waiting in an agent's own sessions, its chat and the workers it started.
 * They block only that agent's work, so its Waiting on you lists them beside its questions.
 *
 * @param projectId - The agent's project id, or null while the agent is unknown.
 * @param tasks - The board's tasks. A prompt one of them already shows as its own wait is left
 *   out, so it isn't listed or counted twice.
 */
export function useAgentSessionApprovals(projectId: string | null, tasks: GlobalTask[] = NO_TASKS) {
  const waitingQuery = useQuery({
    queryKey: ["agent-waiting-sessions", projectId],
    queryFn: () => fetchProjectWaitingSessions(projectId as string),
    enabled: projectId != null,
    refetchInterval: WAITING_SESSIONS_REFETCH_MS,
  });
  const rows = projectId == null ? NO_ROWS : (waitingQuery.data ?? NO_ROWS);
  const { items: allItems, snapshotQueries } = usePendingApprovalItems(rows, {
    enabled: projectId != null,
  });
  const items = useMemo(() => {
    const shown = new Set(
      tasks.flatMap((task) => (task.needs_you && task.approval ? [task.approval.session_id] : [])),
    );
    return shown.size === 0 ? allItems : allItems.filter((item) => !shown.has(item.row.id));
  }, [allItems, tasks]);
  // A prompt with a card is listed above; one only the terminal can answer has none to show.
  const terminalWaits = useMemo(
    () =>
      rows.filter(
        (row) =>
          row.status === "running" && !!row.blocked_on && !(row.pending_elicitations_count ?? 0),
      ),
    [rows],
  );
  const snapshotVersionKey = snapshotQueries.map((query) => query.dataUpdatedAt ?? 0).join(",");
  const verdicts = useApprovalVerdicts(items, snapshotVersionKey);
  return { items, terminalWaits, count: items.length + terminalWaits.length, ...verdicts };
}

/**
 * What a session parked in its terminal waits for, in the chat's words.
 *
 * @param row - A session whose agent is parked on a terminal prompt.
 * @returns e.g. `"Waiting for you in the agent's terminal (approve Write: notes.py)."`
 */
export function terminalWaitText(row: Conversation): string {
  if (row.blocked_on === TERMINAL_PROMPT_BLOCKED_ON) {
    // Inferred from the terminal's screen, so the wording stays tentative.
    return "Something in the agent's terminal may need your input.";
  }
  if (row.blocked_on === "permission prompt") {
    return "Waiting for your approval in the agent's terminal.";
  }
  return `Waiting for you in the agent's terminal (${row.blocked_on}).`;
}

function TerminalWaitCard({ row }: { row: Conversation }) {
  const navigate = useNavigate();
  return (
    <div
      className="flex flex-col gap-2 rounded-md border border-border bg-background p-3"
      data-testid={`agent-terminal-wait-${row.id}`}
    >
      <div className="flex items-start gap-2">
        <SquareTerminalIcon aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          {row.title && <p className="truncate text-sm font-medium">{row.title}</p>}
          <p className="text-sm text-muted-foreground">{terminalWaitText(row)}</p>
        </div>
      </div>
      <Button
        size="xs"
        className="self-end"
        componentId="agent-tasks.open-terminal-wait"
        onClick={() => navigate(`/c/${encodeURIComponent(row.id)}?view=terminal`)}
      >
        Open Terminal view
      </Button>
    </div>
  );
}

/**
 * The agent's waiting approvals, each answerable in place with the session's own card, then
 * the sessions parked on a prompt only their terminal can answer, each opening that terminal.
 */
export function AgentSessionApprovalCards({
  approvals,
}: {
  approvals: ReturnType<typeof useAgentSessionApprovals>;
}) {
  const { items, terminalWaits, verdictFor, failureFor, makeSubmit } = approvals;
  return [
    ...items.map((item: InboxItem) => (
      <PendingApprovalCard
        key={`${item.row.id}:${item.elicitation.elicitationId}`}
        item={item}
        verdict={verdictFor(item)}
        sendFailure={failureFor(item)}
        onSubmit={makeSubmit(item)}
      />
    )),
    ...terminalWaits.map((row) => <TerminalWaitCard key={`terminal:${row.id}`} row={row} />),
  ];
}
