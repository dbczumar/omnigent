import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/apiError";
import { retryTransientErrors } from "@/lib/queryRetry";
import {
  DELETED_OMNI_AGENTS_QUERY_KEY,
  getOmniAgent,
  listDeletedOmniAgents,
  listOmniAgents,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";

/** An agent's folder of a person's memories, `/agents/<agent id>`. */
const AGENT_FOLDER = /^\/agents\/([^/]+)$/;
/** A memory inside an agent's folder, `/agents/<agent id>/<name>`. */
const AGENT_MEMORY = /^\/agents\/([^/]+)\/(.+)$/;

/** The agent whose folder `path` is, or null. */
export function agentOfFolder(path: string): string | null {
  return AGENT_FOLDER.exec(path)?.[1] ?? null;
}

/** The agent id and the memory's own name under it, for a memory in an agent's folder. */
export function parseAgentMemoryPath(path: string): { agentId: string; rest: string } | null {
  const match = AGENT_MEMORY.exec(path);
  return match ? { agentId: match[1], rest: match[2] } : null;
}

/** As fresh as the sidebar keeps its agent lists, so opening folders doesn't refetch them. */
const AGENT_NAMES_STALE_MS = 30_000;

type AgentName =
  | { state: "known"; name: string; archived: boolean }
  | { state: "deleted" }
  | { state: "loading" }
  | { state: "unavailable" };

/**
 * The agent's name from the agent lists, else from the agent itself. Only a 404 for the
 * agent counts as deleted, so a slow or failed lookup never reads as "Deleted agent". An
 * archived agent can be restored, so it keeps its name.
 */
function useAgentName(agentId: string): AgentName {
  const active = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: AGENT_NAMES_STALE_MS,
  });
  const archived = useQuery({
    queryKey: DELETED_OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listDeletedOmniAgents(signal),
    staleTime: AGENT_NAMES_STALE_MS,
  });
  const listed = active.data?.find((agent) => agent.id === agentId);
  const archivedAgent = archived.data?.find((agent) => agent.id === agentId);
  const listsSettled = !active.isPending && !archived.isPending;
  const single = useQuery({
    // The agent settings page's key for the same read, so the two share it.
    queryKey: [...OMNI_AGENTS_QUERY_KEY, agentId],
    queryFn: ({ signal }) => getOmniAgent(agentId, signal),
    enabled: listsSettled && !listed && !archivedAgent,
    staleTime: AGENT_NAMES_STALE_MS,
    // A 404 or 403 answers at once; only a passing failure is tried again.
    retry: retryTransientErrors,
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
export function AgentMemoryLabel({ agentId, rest }: { agentId: string; rest?: string }) {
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
