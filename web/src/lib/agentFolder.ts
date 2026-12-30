import { useQuery } from "@tanstack/react-query";

import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";

/** The folder agents' own folders sit in, under the host user's home. */
const AGENT_FOLDER_PARENT = "omni-agents";

/** The id part of an agent's folder name, as the server builds it from its board's id. */
function agentFolderSuffix(projectId: string): string {
  return (
    projectId
      .toLowerCase()
      .replace(/[^a-z0-9]/g, "")
      .slice(0, 8) || "agent"
  );
}

/** The folder's last segment when it sits in the agents' folder, else null. */
function agentFolderTail(path: string): string | null {
  const segments = path.split(/[\\/]/).filter(Boolean);
  return segments.length >= 2 && segments[segments.length - 2] === AGENT_FOLDER_PARENT
    ? (segments[segments.length - 1] ?? null)
    : null;
}

/**
 * The agent whose own folder *path* is. The folder is named when the agent is made, from the
 * name it had then and its board's id, and keeps that name after the agent renames itself.
 */
export function agentOfFolder(
  path: string | null,
  agents: readonly OmniAgent[] | undefined,
): OmniAgent | undefined {
  const tail = path === null ? null : agentFolderTail(path);
  if (tail === null || agents === undefined) return undefined;
  return agents.find((agent) => {
    const suffix = agentFolderSuffix(agent.project_id);
    return tail === suffix || tail.endsWith(`-${suffix}`);
  });
}

/** The name to show for *path* when it's an agent's own folder: the agent's name now. */
export function useAgentFolderName(path: string | null): string | null {
  const inAgentFolders = path !== null && agentFolderTail(path) !== null;
  const { data } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
    enabled: inAgentFolders,
  });
  return (inAgentFolders && agentOfFolder(path, data)?.name) || null;
}
