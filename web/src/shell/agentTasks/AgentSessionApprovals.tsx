import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import {
  PendingApprovalCard,
  useApprovalVerdicts,
  usePendingApprovalItems,
} from "@/components/approvals/pendingApprovals";
import type { Conversation } from "@/hooks/useConversations";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import type { InboxItem } from "@/lib/inbox";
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
  const snapshotVersionKey = snapshotQueries.map((query) => query.dataUpdatedAt ?? 0).join(",");
  const verdicts = useApprovalVerdicts(items, snapshotVersionKey);
  return { items, ...verdicts };
}

/** The agent's waiting approvals, each answerable in place with the session's own card. */
export function AgentSessionApprovalCards({
  approvals,
}: {
  approvals: ReturnType<typeof useAgentSessionApprovals>;
}) {
  const { items, verdictFor, failureFor, makeSubmit } = approvals;
  return items.map((item: InboxItem) => (
    <PendingApprovalCard
      key={`${item.row.id}:${item.elicitation.elicitationId}`}
      item={item}
      verdict={verdictFor(item)}
      sendFailure={failureFor(item)}
      onSubmit={makeSubmit(item)}
    />
  ));
}
