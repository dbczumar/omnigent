import { useQuery } from "@tanstack/react-query";
import { authenticatedFetch } from "@/lib/identity";
import { getOmnigentServerIdentity } from "@/lib/host";

/** The model and effort a new chat in an agent's project starts on; nulls elsewhere. */
export interface AgentLaunchDefaults {
  model: string | null;
  effort: string | null;
}

async function fetchAgentLaunchDefaults(
  hostId: string,
  harness: string,
  projectId: string,
): Promise<AgentLaunchDefaults> {
  const res = await authenticatedFetch(
    `/v1/hosts/${encodeURIComponent(hostId)}/harnesses/${encodeURIComponent(harness)}/agent-defaults?project_id=${encodeURIComponent(projectId)}`,
  );
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const body = (await res.json()) as Partial<AgentLaunchDefaults>;
  return { model: body.model ?? null, effort: body.effort ?? null };
}

/**
 * What the server will start an agent's new chat on, so the composer shows it
 * before the session exists. `undefined` while loading or when disabled.
 */
export function useAgentLaunchDefaults(
  hostId: string | null,
  harness: string | null,
  projectId: string | null,
  enabled = true,
): AgentLaunchDefaults | undefined {
  const server = getOmnigentServerIdentity();
  const { data } = useQuery({
    queryKey: ["agent-launch-defaults", hostId, harness, projectId, server],
    queryFn: () =>
      fetchAgentLaunchDefaults(hostId as string, harness as string, projectId as string),
    enabled: enabled && hostId !== null && harness !== null && projectId !== null,
    staleTime: 60_000,
    retry: 2,
  });
  return data;
}
