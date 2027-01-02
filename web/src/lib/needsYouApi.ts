// "Needs you": tasks that wait on the user. Systemic failures (one cause hitting
// many tasks) arrive as a single blocker group instead of one row per task.

import { apiErrorFromResponse } from "@/lib/apiError";
import type { TaskPauseReason } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";

export type SystemicBlockerKind =
  "model_budget" | "offline_host" | "broken_connector" | "spend_limit" | "other";

export interface SystemicBlockerGroup {
  id: string;
  /** Server grouping key for atomic bulk-unblock; falls back to `id` when omitted. */
  group_key?: string;
  kind: SystemicBlockerKind;
  title: string;
  detail: string | null;
  affected_task_ids: string[];
  affected_count: number;
  action_label: string;
  /** In-app link to fix the cause, such as a sign-in page. */
  action_url?: string | null;
  /** Whether the server can resume every affected task with one request. */
  can_bulk_unblock: boolean;
}

export interface NeedsYouFeedItem {
  id: string;
  task_id: string;
  agent_id: string | null;
  kind: string;
  prompt: string;
  group_key?: string | null;
  created_at: number;
}

export interface NeedsYouFeed {
  items: NeedsYouFeedItem[];
  systemic_banners: SystemicBlockerGroup[];
  open_count: number;
}

export interface BulkUnblockResult {
  resumed_count: number;
  task_ids: string[];
}

export interface NeedsYouTaskLike {
  id: string;
  paused?: boolean | null;
  pause_reason?: TaskPauseReason | null;
  lifecycle_state?: string | null;
}

export const NEEDS_YOU_QUERY_KEY = ["omni-needs-you"] as const;
export const DERIVED_SPEND_LIMIT_BLOCKER_ID = "derived:spend_limit";

interface RawSystemicBanner {
  id?: string;
  group_key?: string;
  kind?: SystemicBlockerKind;
  notice_kind?: string | null;
  action_kind?: string | null;
  title?: string;
  detail?: string | null;
  message?: string | null;
  affected_task_ids?: string[];
  affected_count?: number;
  action_label?: string | null;
  action_url?: string | null;
  can_bulk_unblock?: boolean;
}

const NOTICE_KIND_MAP: Record<string, SystemicBlockerKind> = {
  budget_exhausted: "spend_limit",
  auth_expired: "broken_connector",
  host_offline: "offline_host",
  rate_limited: "model_budget",
};

export function normalizeSystemicBanner(raw: RawSystemicBanner): SystemicBlockerGroup {
  const affectedTaskIds = Array.isArray(raw.affected_task_ids) ? raw.affected_task_ids : [];
  const affectedCount =
    typeof raw.affected_count === "number" ? raw.affected_count : affectedTaskIds.length;
  const id = raw.id ?? raw.group_key ?? raw.title ?? "systemic-blocker";
  const canBulkUnblock =
    typeof raw.can_bulk_unblock === "boolean"
      ? raw.can_bulk_unblock
      : raw.action_kind === "bulk_unblock" || raw.action_kind === "reauthenticate";
  const kind: SystemicBlockerKind =
    raw.kind ?? (raw.notice_kind ? (NOTICE_KIND_MAP[raw.notice_kind] ?? "other") : "other");
  return {
    id,
    group_key: raw.group_key ?? id,
    kind,
    title: raw.title ?? "Action needed",
    detail: raw.detail ?? raw.message ?? null,
    affected_task_ids: affectedTaskIds,
    affected_count: affectedCount,
    action_label:
      raw.action_label ??
      (canBulkUnblock ? `Unblock & resume all (${affectedCount})` : "Open settings"),
    action_url: raw.action_url ?? null,
    can_bulk_unblock: canBulkUnblock,
  };
}

export async function getNeedsYouFeed(signal?: AbortSignal): Promise<NeedsYouFeed> {
  const res = await authenticatedFetch("/v1/needs-you", {
    signal,
    headers: { Accept: "application/json" },
  });
  if (res.status === 404) {
    return { items: [], systemic_banners: [], open_count: 0 };
  }
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as {
    items?: NeedsYouFeedItem[];
    systemic_banners?: RawSystemicBanner[];
    open_count?: number;
  } | null;
  const items = Array.isArray(body?.items) ? body.items : [];
  const systemic_banners = Array.isArray(body?.systemic_banners)
    ? body.systemic_banners.map(normalizeSystemicBanner)
    : [];
  const open_count = typeof body?.open_count === "number" ? body.open_count : items.length;
  return { items, systemic_banners, open_count };
}

export async function answerNeedsYouItem(
  itemId: string,
  answer: { text?: string; decision?: string },
): Promise<void> {
  const res = await authenticatedFetch(`/v1/needs-you/${encodeURIComponent(itemId)}/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(answer),
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
}

export async function bulkUnblockSystemicBlocker(groupKey: string): Promise<BulkUnblockResult> {
  const res = await authenticatedFetch("/v1/needs-you/bulk-unblock", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ group_key: groupKey }),
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as Partial<BulkUnblockResult> | null;
  const taskIds = Array.isArray(body?.task_ids) ? body.task_ids : [];
  return {
    resumed_count: typeof body?.resumed_count === "number" ? body.resumed_count : taskIds.length,
    task_ids: taskIds,
  };
}

function isBudgetPaused(task: NeedsYouTaskLike): boolean {
  return task.pause_reason === "budget" || task.lifecycle_state === "paused_budget";
}

function blockerSignature(blocker: SystemicBlockerGroup): string {
  const sortedIds = [...blocker.affected_task_ids].sort().join(",");
  return [
    blocker.kind,
    blocker.title,
    blocker.detail ?? "",
    blocker.action_url ?? "",
    sortedIds,
  ].join("\0");
}

/**
 * The blockers to show above Needs you, and the task ids they absorb. Server
 * blockers are authoritative, except zero-paused or duplicate banners are
 * suppressed so stale entries never stack. Budget-paused tasks the server did
 * not group are collapsed locally into one spend-limit group (two or more), so
 * the list never floods with duplicate systemic items.
 */
export function collapseSystemicBlockers<T extends NeedsYouTaskLike>(
  tasks: T[],
  serverBlockers?: SystemicBlockerGroup[] | null,
): { blockers: SystemicBlockerGroup[]; hiddenTaskIds: Set<string> } {
  const blockers: SystemicBlockerGroup[] = [];
  const seenKeys = new Set<string>();
  const seenSignatures = new Set<string>();
  const covered = new Set<string>();
  for (const blocker of serverBlockers ?? []) {
    if (blocker.affected_count <= 0 && blocker.affected_task_ids.length === 0) continue;
    const key = blocker.group_key ?? blocker.id;
    const sig = blockerSignature(blocker);
    if (seenKeys.has(key) || seenSignatures.has(sig)) continue;
    seenKeys.add(key);
    seenSignatures.add(sig);
    blockers.push(blocker);
    for (const id of blocker.affected_task_ids) covered.add(id);
  }

  const budgetTaskIds = tasks
    .filter((task) => isBudgetPaused(task) && !covered.has(task.id))
    .map((task) => task.id);
  if (budgetTaskIds.length >= 2) {
    const count = budgetTaskIds.length;
    blockers.push({
      id: DERIVED_SPEND_LIMIT_BLOCKER_ID,
      kind: "spend_limit",
      title: "Monthly spend limit reached",
      detail:
        "Raise the agent's monthly spend limit in Agent settings or wait until next month, then retry.",
      affected_task_ids: budgetTaskIds,
      affected_count: count,
      action_label: "Review spend limit",
      action_url: null,
      can_bulk_unblock: false,
    });
    for (const id of budgetTaskIds) covered.add(id);
  }

  const taskIds = new Set(tasks.map((task) => task.id));
  const hiddenTaskIds = new Set([...covered].filter((id) => taskIds.has(id)));
  return { blockers, hiddenTaskIds };
}
