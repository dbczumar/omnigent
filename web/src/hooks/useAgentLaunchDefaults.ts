import { useQuery } from "@tanstack/react-query";
import { apiErrorFromResponse } from "@/lib/apiError";
import { authenticatedFetch } from "@/lib/identity";
import { getOmnigentServerIdentity } from "@/lib/host";
import { isRetryableRequestError, withReadDeadline, retryTransientErrors } from "@/lib/queryRetry";

/** The model and effort a new chat in an agent's project starts on; nulls elsewhere. */
export interface AgentLaunchDefaults {
  model: string | null;
  effort: string | null;
}

function fetchAgentLaunchDefaults(
  hostId: string,
  harness: string,
  projectId: string,
): Promise<AgentLaunchDefaults> {
  return withReadDeadline(async (signal) => {
    const res = await authenticatedFetch(
      `/v1/hosts/${encodeURIComponent(hostId)}/harnesses/${encodeURIComponent(harness)}/agent-defaults?project_id=${encodeURIComponent(projectId)}`,
      { signal },
    );
    // An ApiError lets a lasting refusal (no such host, not your project) fail at once.
    if (!res.ok) throw await apiErrorFromResponse(res);
    const body = (await res.json()) as Partial<AgentLaunchDefaults>;
    return { model: body.model ?? null, effort: body.effort ?? null };
  });
}

// The server answers with no model while the host can't list its models yet (a cold
// probe right after a restart), so ask again for about a minute rather than keep that.
const MODELLESS_REFETCH_MS = 5_000;
const MODELLESS_REFETCH_LIMIT = 12;

/**
 * What the server will start an agent's new chat on, so the composer shows it
 * before the session exists. `data` is `undefined` while loading, on error or
 * when disabled; `pending` is true only while an enabled first fetch is in flight.
 * `failed` is true once a first fetch's transient failure outlasted its retries;
 * `retry` asks again and settles once that read does.
 */
export function useAgentLaunchDefaults(
  hostId: string | null,
  harness: string | null,
  projectId: string | null,
  enabled = true,
): {
  data: AgentLaunchDefaults | undefined;
  pending: boolean;
  failed: boolean;
  retry: () => Promise<unknown>;
} {
  const server = getOmnigentServerIdentity();
  const active = enabled && hostId !== null && harness !== null && projectId !== null;
  const { data, isPending, isLoadingError, error, refetch } = useQuery({
    queryKey: ["agent-launch-defaults", hostId, harness, projectId, server],
    queryFn: () =>
      fetchAgentLaunchDefaults(hostId as string, harness as string, projectId as string),
    enabled: active,
    staleTime: 60_000,
    retry: retryTransientErrors,
    refetchInterval: (query) =>
      query.state.data?.model === null &&
      query.state.dataUpdateCount + query.state.errorUpdateCount <= MODELLESS_REFETCH_LIMIT
        ? MODELLESS_REFETCH_MS
        : false,
  });
  return {
    data,
    pending: active && isPending,
    // A refusal (offline host, no such project) is shown elsewhere and won't change on a retry.
    failed: active && isLoadingError && isRetryableRequestError(error),
    retry: () => refetch(),
  };
}

function fetchChatLaunchDefaults(hostId: string, harness: string): Promise<AgentLaunchDefaults> {
  return withReadDeadline(async (signal) => {
    const res = await authenticatedFetch(
      `/v1/hosts/${encodeURIComponent(hostId)}/harnesses/${encodeURIComponent(harness)}/chat-defaults`,
      { signal },
    );
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const body = (await res.json()) as Partial<AgentLaunchDefaults>;
    return { model: body.model ?? null, effort: body.effort ?? null };
  });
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
    // custom-lint: disable-next=web-transient-retry -- a miss keeps the saved model; Send shouldn't wait
    retry: false,
  });
  return { data, pending: active && isPending };
}
