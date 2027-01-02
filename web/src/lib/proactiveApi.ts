// Client for Pillar 1 proactive live watches and blocker notices.

import { apiErrorFromResponse } from "@/lib/apiError";
import { authenticatedFetch } from "@/lib/identity";

export type LiveWatchState = "active" | "resolved" | "expired" | "canceled";

export interface LiveWatch {
  id: string;
  agent_id: string;
  goal_id?: string | null;
  target_ref: string;
  source: string;
  title: string;
  check_interval_seconds: number;
  ttl_seconds: number;
  state: LiveWatchState;
  started_at: number;
  last_checked_at?: number | null;
  check_count: number;
  resolution_summary?: string | null;
  resolved_at?: number | null;
}

export interface LiveWatchUpdateInput {
  title?: string;
  target_ref?: string;
  check_interval_seconds?: number;
}

export interface ProactiveNotice {
  id: string;
  agent_id: string;
  kind: string;
  title: string;
  detail: string;
  error_code?: string | null;
  occurrences: number;
  created_at: number;
  updated_at: number;
  resolved_at?: number | null;
}

export function formatWatchCadence(seconds: number): string {
  if (seconds < 60) return `Every ${seconds}s`;
  if (seconds % 3600 === 0) {
    const hours = seconds / 3600;
    return hours === 1 ? "Every 1h" : `Every ${hours}h`;
  }
  if (seconds % 60 === 0) {
    const mins = seconds / 60;
    return `Every ${mins}m`;
  }
  const mins = Math.round(seconds / 60);
  return `Every ~${mins}m`;
}

export async function listAgentWatches(
  agentId: string,
  signal?: AbortSignal,
): Promise<LiveWatch[]> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(agentId)}/proactive/watches?state=active`,
    { signal },
  );
  if (res.status === 404) return [];
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { watches?: LiveWatch[] };
  return body.watches ?? [];
}

export async function listAllActiveWatches(signal?: AbortSignal): Promise<LiveWatch[]> {
  const res = await authenticatedFetch("/v1/omni-agents/proactive/watches?state=active", {
    signal,
  });
  if (res.status === 404) return [];
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { watches?: LiveWatch[] };
  return body.watches ?? [];
}

export async function updateAgentWatch(
  agentId: string,
  watchId: string,
  input: LiveWatchUpdateInput,
): Promise<LiveWatch> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(agentId)}/proactive/watches/${encodeURIComponent(watchId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      retryRateLimited: false,
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { watch: LiveWatch };
  return body.watch;
}

export async function resolveAgentWatch(
  agentId: string,
  watchId: string,
  summary = "Stopped by user",
): Promise<LiveWatch> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(agentId)}/proactive/watches/${encodeURIComponent(watchId)}/resolve`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ state: "canceled", resolution_summary: summary }),
      retryRateLimited: false,
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { watch: LiveWatch };
  return body.watch;
}

export async function listAgentNotices(
  agentId: string,
  signal?: AbortSignal,
): Promise<ProactiveNotice[]> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(agentId)}/proactive/notices`,
    { signal },
  );
  if (res.status === 404) return [];
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { notices?: ProactiveNotice[] };
  return body.notices ?? [];
}

export async function resolveAgentNotice(agentId: string, noticeId: string): Promise<void> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(agentId)}/proactive/notices/${encodeURIComponent(noticeId)}/resolve`,
    { method: "POST", retryRateLimited: false },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
}
