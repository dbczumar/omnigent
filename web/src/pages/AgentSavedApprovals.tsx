// An agent's saved "Don't ask again" rules on its Settings page. An Editor sees their own;
// a Manager sees everyone's, grouped by person. Either can revoke the rules they see.
// Revoking applies to the next worker: running workers keep their rules until they end.

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { SettingsGroup } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { useViewerId } from "@/hooks/useViewerId";
import {
  canEditOmniAgent,
  listOmniAgentStandingApprovals,
  OMNI_AGENTS_QUERY_KEY,
  omniAgentStandingApprovalsQueryKey,
  revokeOmniAgentStandingApproval,
  type OmniAgent,
  type OmniAgentStandingApproval,
} from "@/lib/omniAgentsApi";
import { ApiError } from "@/lib/apiError";
import { retryTransientErrors } from "@/lib/queryRetry";
import { personName } from "@/projectHome/factoryTicketLabels";

export function AgentSavedApprovals({ agent }: { agent: Pick<OmniAgent, "id" | "access"> }) {
  // The server answers everyone's list only to Managers; an Editor's is their own.
  const manager = canEditOmniAgent(agent);
  const owner = manager ? "all" : "me";
  const viewerId = useViewerId();
  const approvals = useQuery({
    queryKey: omniAgentStandingApprovalsQueryKey(agent.id, owner),
    // A server without Factory answers 400; no rule can exist there, so it's the empty list.
    queryFn: ({ signal }) =>
      listOmniAgentStandingApprovals(agent.id, owner, signal).catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 400) return [];
        throw error;
      }),
    retry: retryTransientErrors,
  });

  const nameOf = (person: string) => (person === viewerId ? "You" : personName(person));
  const sections: { person: string | null; rules: OmniAgentStandingApproval[] }[] =
    manager && approvals.data
      ? groupByOwner(approvals.data)
      : [{ person: null, rules: approvals.data ?? [] }];

  return (
    <SettingsGroup title="Saved approvals" testId="agent-settings-saved-approvals">
      {approvals.isError && !approvals.data ? (
        <p className="text-ui text-muted-foreground">
          Couldn't load the saved approvals. Try again later.
        </p>
      ) : !approvals.data ? (
        <p className="text-ui text-muted-foreground">Loading…</p>
      ) : approvals.data.length === 0 ? (
        <p
          className="text-ui text-muted-foreground"
          data-testid="agent-settings-saved-approvals-empty"
        >
          No saved approvals
        </p>
      ) : (
        <div className="flex flex-col gap-4">
          {sections.map(({ person, rules }) => (
            <div
              key={person ?? "own"}
              className="flex flex-col gap-2"
              data-testid="agent-settings-saved-approvals-group"
            >
              {person !== null && (
                <h3 className="text-sm text-muted-foreground">{nameOf(person)}</h3>
              )}
              <ul
                aria-label={person === null ? "Your saved approvals" : undefined}
                className="flex flex-col divide-y divide-border"
              >
                {rules.map((approval) => (
                  <SavedApprovalItem
                    key={approval.id}
                    agentId={agent.id}
                    approval={approval}
                    savedBy={approval.owner === viewerId ? "you" : personName(approval.owner)}
                  />
                ))}
              </ul>
            </div>
          ))}
          <p className="text-sm text-muted-foreground">
            Revoking applies to the next worker. Workers already running keep theirs until they end.
          </p>
        </div>
      )}
    </SettingsGroup>
  );
}

/** Rules by the person who saved them, in the order the list gave them. */
function groupByOwner(
  approvals: OmniAgentStandingApproval[],
): { person: string; rules: OmniAgentStandingApproval[] }[] {
  const byOwner = new Map<string, OmniAgentStandingApproval[]>();
  for (const approval of approvals) {
    byOwner.set(approval.owner, [...(byOwner.get(approval.owner) ?? []), approval]);
  }
  return [...byOwner].map(([person, rules]) => ({ person, rules }));
}

function savedWhen(epochSeconds: number): string {
  if (!epochSeconds) return "";
  return new Date(epochSeconds * 1000).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function SavedApprovalItem({
  agentId,
  approval,
  savedBy,
}: {
  agentId: string;
  approval: OmniAgentStandingApproval;
  savedBy: string;
}) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const revoke = async () => {
    setRevoking(true);
    setError(null);
    try {
      await revokeOmniAgentStandingApproval(agentId, approval.id);
      await queryClient.invalidateQueries({
        queryKey: [...OMNI_AGENTS_QUERY_KEY, agentId, "standing-approvals"],
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setConfirming(false);
      // Someone may have revoked it already; a fresh list drops the stale row.
      void queryClient.invalidateQueries({
        queryKey: [...OMNI_AGENTS_QUERY_KEY, agentId, "standing-approvals"],
      });
    } finally {
      setRevoking(false);
    }
  };

  return (
    <li
      className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0"
      data-testid="agent-settings-saved-approval"
    >
      <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between md:gap-6">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-medium break-words">{approval.label}</span>
          <span className="text-sm text-muted-foreground break-words">
            Saved by {savedBy} on {savedWhen(approval.created_at)}
          </span>
        </div>
        {!confirming && (
          <div className="flex shrink-0 gap-2">
            <Button size="sm" variant="destructive" onClick={() => setConfirming(true)}>
              Revoke
            </Button>
          </div>
        )}
      </div>
      {confirming && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-ui">Revoke {approval.label}? Its next worker will ask again.</span>
          <Button size="sm" variant="destructive" disabled={revoking} onClick={() => void revoke()}>
            Revoke approval
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>
            Cancel
          </Button>
        </div>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}
