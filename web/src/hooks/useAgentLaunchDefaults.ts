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
 * before the session exists. `data` is `undefined` while loading, on error or
 * when disabled; `pending` is true only while an enabled first fetch is in flight.
 */
export function useAgentLaunchDefaults(
  hostId: string | null,
  harness: string | null,
  projectId: string | null,
  enabled = true,
): { data: AgentLaunchDefaults | undefined; pending: boolean } {
  const server = getOmnigentServerIdentity();
  const active = enabled && hostId !== null && harness !== null && projectId !== null;
  const { data, isPending } = useQuery({
    queryKey: ["agent-launch-defaults", hostId, harness, projectId, server],
    queryFn: () =>
      fetchAgentLaunchDefaults(hostId as string, harness as string, projectId as string),
    enabled: active,
    staleTime: 60_000,
    retry: 2,
  });
  return { data, pending: active && isPending };
}

async function fetchChatLaunchDefaults(
  hostId: string,
  harness: string,
): Promise<AgentLaunchDefaults> {
  const res = await authenticatedFetch(
    `/v1/hosts/${encodeURIComponent(hostId)}/harnesses/${encodeURIComponent(harness)}/chat-defaults`,
  );
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const body = (await res.json()) as Partial<AgentLaunchDefaults>;
  return { model: body.model ?? null, effort: body.effort ?? null };
}

/**
 * What a plain new chat starts on when nobody picked: the strongest model the host
 * offers for the harness, at Medium where it takes one. Same shape as
 * {@link useAgentLaunchDefaults}.
 */
export function useChatLaunchDefaults(
  hostId: string | null,
  harness: string | null,
  enabled = true,
): { data: AgentLaunchDefaults | undefined; pending: boolean } {
  const server = getOmnigentServerIdentity();
  const active = enabled && hostId !== null && harness !== null;
  const { data, isPending } = useQuery({
    queryKey: ["chat-launch-defaults", hostId, harness, server],
    queryFn: () => fetchChatLaunchDefaults(hostId as string, harness as string),
    enabled: active,
    staleTime: 60_000,
    // A failed lookup leaves the saved model in place, so Send doesn't wait on retries.
    retry: false,
  });
  return { data, pending: active && isPending };
}
