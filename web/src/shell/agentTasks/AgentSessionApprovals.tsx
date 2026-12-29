import { useMemo } from "react";

import {
  PendingApprovalCard,
  useApprovalVerdicts,
  usePendingApprovalItems,
} from "@/components/approvals/pendingApprovals";
import { useConversations } from "@/hooks/useConversations";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { InboxItem } from "@/lib/inbox";

const NO_TASKS: GlobalTask[] = [];

/**
 * The tool approvals waiting in an agent's own sessions, its chat and the workers it started.
 * They block only that agent's work, so its Waiting on you lists them beside its questions.
 *
 * @param agentName - The agent's project name, or null while the agent is unknown.
 * @param tasks - The board's tasks. A prompt one of them already shows as its own wait is left
 *   out, so it isn't listed or counted twice.
 */
export function useAgentSessionApprovals(agentName: string | null, tasks: GlobalTask[] = NO_TASKS) {
  const listQuery = useConversations("", false, { enabled: agentName != null }, agentName ?? "");
  const rows = useMemo(
    () => (agentName == null ? [] : (listQuery.data?.pages ?? []).flatMap((page) => page.data)),
    [agentName, listQuery.data],
  );
  const { items: allItems, snapshotQueries } = usePendingApprovalItems(rows, {
    enabled: agentName != null,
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
