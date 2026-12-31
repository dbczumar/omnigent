import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/apiError";
import {
  DELETED_OMNI_AGENTS_QUERY_KEY,
  getOmniAgent,
  listDeletedOmniAgents,
  listOmniAgents,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";

/** Where an agent keeps a person's memories: `/agents/<agent id>/...`. */
const AGENT_MEMORY_PATH = /^\/agents\/([^/]+)(?:\/(.+))?$/;

/** The agent id and the memory's own name under it, for an agent-scoped path. */
export function parseAgentMemoryPath(
  path: string,
): { agentId: string; rest: string | null } | null {
  const match = AGENT_MEMORY_PATH.exec(path);
  return match ? { agentId: match[1], rest: match[2] ?? null } : null;
}

type AgentName =
  | { state: "known"; name: string; archived: boolean }
  | { state: "deleted" }
  | { state: "loading" }
  | { state: "unavailable" };

/**
 * The agent's name from the agent lists, else from the agent itself. Only a 404 for the
 * agent counts as deleted, so a slow or failed lookup never reads as "Deleted agent".
 */
function useAgentName(agentId: string): AgentName {
  const active = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
  });
  const archived = useQuery({
    queryKey: DELETED_OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listDeletedOmniAgents(signal),
  });
  const listed = active.data?.find((agent) => agent.id === agentId);
  const archivedAgent = archived.data?.find((agent) => agent.id === agentId);
  const listsSettled = !active.isPending && !archived.isPending;
  const single = useQuery({
    queryKey: [...OMNI_AGENTS_QUERY_KEY, "memory-owner", agentId],
    queryFn: ({ signal }) => getOmniAgent(agentId, signal),
    enabled: listsSettled && !listed && !archivedAgent,
    retry: (failures, error) =>
      !(error instanceof ApiError && error.status === 404) && failures < 2,
  });
  if (listed) return { state: "known", name: listed.name, archived: false };
  if (archivedAgent) return { state: "known", name: archivedAgent.name, archived: true };
  if (single.data) {
    return { state: "known", name: single.data.name, archived: single.data.deleted_at != null };
  }
  if (single.error instanceof ApiError && single.error.status === 404) return { state: "deleted" };
  if (single.isError) return { state: "unavailable" };
  return { state: "loading" };
}

function agentLabel(agent: AgentName): string {
  switch (agent.state) {
    case "known":
      return agent.archived ? `${agent.name} (archived)` : agent.name;
    case "deleted":
      return "Deleted agent";
    case "loading":
      return "Loading agent…";
    case "unavailable":
      return "Agent name unavailable";
  }
}

/** An agent-scoped memory's row label: the agent's name, then the memory's own name. */
export function AgentMemoryLabel({ agentId, rest }: { agentId: string; rest: string | null }) {
  const agent = useAgentName(agentId);
  return (
    <span className="min-w-0">
      <span className={agent.state === "known" ? undefined : "text-muted-foreground"}>
        {agentLabel(agent)}
      </span>
      {rest && (
        <>
          {" "}
          <span className="text-muted-foreground">›</span> <span className="break-all">{rest}</span>
        </>
      )}
    </span>
  );
}
