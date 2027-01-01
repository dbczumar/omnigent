// Goals: a persistent outcome an agent (or a person, across agents) works
// toward. Tasks link to a goal; the counts here are server-aggregated.

import { apiErrorFromResponse } from "@/lib/apiError";
import { authenticatedFetch } from "@/lib/identity";

export type GoalStatus = "active" | "achieved" | "paused" | "archived";
export type GoalPriority = "urgent" | "high" | "normal" | "low";
export type GoalCreatedBy = "user" | "agent";

export interface Goal {
  id: string;
  /** Owning agent, or null for a person's cross-agent personal goal. */
  agent_id: string | null;
  agent_name?: string | null;
  agent_icon?: string | null;
  owner_user_id?: string | null;
  title: string;
  /** Success criteria or target metric; optional. */
  description: string | null;
  status: GoalStatus;
  priority: GoalPriority;
  /** Optional target date as unix epoch seconds. */
  target_date?: number | null;
  created_by: GoalCreatedBy;
  created_at: number;
  updated_at: number;
  active_tasks: number;
  done_tasks: number;
  needs_you_count: number;
  projects_count: number;
}

export interface GoalSummary {
  id: string;
  title: string;
  status?: GoalStatus;
}

export interface GoalCreateInput {
  title: string;
  description?: string | null;
  priority?: GoalPriority;
  /** Owning agent. Omit or null for a personal goal. */
  agent_id?: string | null;
}

export interface GoalUpdateInput {
  title?: string;
  description?: string | null;
  status?: GoalStatus;
  priority?: GoalPriority;
}

export interface GlobalGoalsParams {
  /** Omitted or "all" returns every status. */
  status?: GoalStatus | "all";
  /** Restrict to one agent's goals. Omitted or null returns all accessible goals. */
  agentId?: string | null;
}

export const GOALS_QUERY_KEY = ["omni-goals"] as const;

export function agentGoalsQueryKey(agentId: string) {
  return [...GOALS_QUERY_KEY, "agent", agentId] as const;
}

export function globalGoalsQueryKey(params: GlobalGoalsParams = {}) {
  return [...GOALS_QUERY_KEY, "global", params.status ?? "all", params.agentId ?? null] as const;
}

function normalizeCount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function normalizeGoal(raw: Goal): Goal {
  return {
    ...raw,
    active_tasks: normalizeCount(raw.active_tasks),
    done_tasks: normalizeCount(raw.done_tasks),
    needs_you_count: normalizeCount(raw.needs_you_count),
    projects_count: normalizeCount(raw.projects_count),
  };
}

// The server answers with either a bare array or an `{ data: [...] }` envelope.
function unwrapGoals(body: unknown): Goal[] {
  const list = Array.isArray(body)
    ? body
    : body !== null && typeof body === "object" && Array.isArray((body as { data?: unknown }).data)
      ? (body as { data: unknown[] }).data
      : [];
  return (list as Goal[]).map(normalizeGoal);
}

function unwrapGoal(body: unknown): Goal {
  const raw =
    body !== null && typeof body === "object" && "data" in body
      ? (body as { data: Goal }).data
      : (body as Goal);
  return normalizeGoal(raw);
}

const MAX_GOAL_PAGES = 10;

async function fetchGoalList(
  url: string,
  signal?: AbortSignal,
  cursor: string | null = null,
  page = 0,
): Promise<Goal[]> {
  if (page >= MAX_GOAL_PAGES) return [];
  const pageUrl = cursor
    ? `${url}${url.includes("?") ? "&" : "?"}cursor=${encodeURIComponent(cursor)}`
    : url;
  const res = await authenticatedFetch(pageUrl, {
    signal,
    headers: { Accept: "application/json" },
  });
  // An older backend without goals yet: the UI shows an empty list, not an error.
  if (res.status === 404) return [];
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body: unknown = await res.json();
  const items = unwrapGoals(body);
  const envelope =
    body !== null && typeof body === "object"
      ? (body as { has_more?: unknown; next_cursor?: unknown })
      : null;
  if (
    envelope?.has_more === true &&
    typeof envelope.next_cursor === "string" &&
    envelope.next_cursor.length > 0
  ) {
    const rest = await fetchGoalList(url, signal, envelope.next_cursor, page + 1);
    return [...items, ...rest];
  }
  return items;
}

async function sendGoalJson(url: string, method: string, body: unknown): Promise<Goal> {
  const res = await authenticatedFetch(url, {
    method,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return unwrapGoal(await res.json());
}

export function listAgentGoals(agentId: string, signal?: AbortSignal): Promise<Goal[]> {
  return fetchGoalList(`/v1/omni-agents/${encodeURIComponent(agentId)}/goals`, signal);
}

export function createAgentGoal(agentId: string, input: GoalCreateInput): Promise<Goal> {
  const { agent_id: _ignored, ...body } = input;
  return sendGoalJson(`/v1/omni-agents/${encodeURIComponent(agentId)}/goals`, "POST", body);
}

export function listGlobalGoals(
  params: GlobalGoalsParams = {},
  signal?: AbortSignal,
): Promise<Goal[]> {
  const query = new URLSearchParams();
  if (params.status && params.status !== "all") query.set("status", params.status);
  if (params.agentId) query.set("agent_id", params.agentId);
  const suffix = query.toString();
  return fetchGoalList(`/v1/goals${suffix ? `?${suffix}` : ""}`, signal);
}

/** Creates a goal for `input.agent_id`, or a personal goal when it is omitted. */
export function createGlobalGoal(input: GoalCreateInput): Promise<Goal> {
  if (input.agent_id) return createAgentGoal(input.agent_id, input);
  return sendGoalJson("/v1/goals", "POST", {
    title: input.title,
    description: input.description ?? null,
    priority: input.priority,
    agent_id: null,
  });
}

export function updateGoal(goalId: string, patch: GoalUpdateInput): Promise<Goal> {
  return sendGoalJson(`/v1/goals/${encodeURIComponent(goalId)}`, "PATCH", patch);
}

export async function deleteGoal(goalId: string): Promise<void> {
  const res = await authenticatedFetch(`/v1/goals/${encodeURIComponent(goalId)}`, {
    method: "DELETE",
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
}

/**
 * A concise count line for a goal, skipping zero parts:
 * "1 needs you · 2 active · 4 done", "3 active · 1 project".
 */
export function formatGoalCounts(
  goal: Pick<Goal, "needs_you_count" | "active_tasks" | "done_tasks" | "projects_count">,
): string {
  const parts: string[] = [];
  if (goal.needs_you_count > 0) parts.push(`${goal.needs_you_count} needs you`);
  if (goal.active_tasks > 0) parts.push(`${goal.active_tasks} active`);
  if (goal.done_tasks > 0) parts.push(`${goal.done_tasks} done`);
  if (goal.projects_count > 0) {
    parts.push(`${goal.projects_count} ${goal.projects_count === 1 ? "project" : "projects"}`);
  }
  return parts.length > 0 ? parts.join(" · ") : "No tasks yet";
}
