// Extended endpoints for Omni Agents: memory/skill saves, spend, deletion,
// working state, worker harness, sources, Slack app, skills, and standing approvals.

import { authenticatedFetch } from "./identity";
import { apiErrorFromResponse } from "./apiError";
import type { OmniAgent } from "./omniAgentsApi";

const BASE = "/v1/omni-agents";
const OMNI_AGENTS_QUERY_KEY = ["omni-agents"] as const;

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as T;
}

/** A shared-memory write waiting for the caller's choice. */
export interface OmniMemorySave {
  id: string;
  path: string;
  text: string;
}

/** Where a memory save went: `everyone` is shared memory, `mine` the caller's own. */
export type OmniMemorySaveChoice = "everyone" | "mine";

function memorySaveUrl(agentId: string, saveId: string): string {
  // An agent's project id is its agent id; the save waits in that project's memory.
  return `/v1/projects/${encodeURIComponent(agentId)}/memory/saves/${encodeURIComponent(saveId)}`;
}

/** The pending save, for the person it waits on; anyone else, or once answered, gets a 404. */
export async function getOmniMemorySave(agentId: string, saveId: string): Promise<OmniMemorySave> {
  return json(await authenticatedFetch(memorySaveUrl(agentId, saveId)));
}

export async function answerOmniMemorySave(
  agentId: string,
  saveId: string,
  choice: OmniMemorySaveChoice,
): Promise<{ id: string; choice: OmniMemorySaveChoice; path: string }> {
  return json(
    await authenticatedFetch(memorySaveUrl(agentId, saveId), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice }),
      retryRateLimited: true,
      replaces: `omni-memory-save:${saveId}:choice`,
    }),
  );
}

/** A skill write waiting for the caller's OK, or saved immediately with Undo. */
export interface OmniSkillSave {
  id: string;
  name: string;
  /** `delete` asks to remove the skill; `save` to create or change it. */
  action: "save" | "delete";
  /** True when the skill was saved and activated immediately and can be undone. */
  applied?: boolean;
  /** True when Undo is still available for this save. */
  can_undo?: boolean;
  description: string | null;
  instructions: string | null;
  files: string[];
  removed_files: string[];
  /** How the person answered it; absent while a held save waits. */
  status?: "saved" | "deleted" | "discarded" | "undone";
}

export type OmniSkillSaveChoice = "everyone" | "discard" | "undo";

function skillSaveUrl(agentId: string, saveId: string): string {
  return `${BASE}/${encodeURIComponent(agentId)}/skill-saves/${encodeURIComponent(saveId)}`;
}

/** The skill save and any answer, for the person it waits on; anyone else gets a 404. */
export async function getOmniSkillSave(agentId: string, saveId: string): Promise<OmniSkillSave> {
  return json(await authenticatedFetch(skillSaveUrl(agentId, saveId)));
}

export async function answerOmniSkillSave(
  agentId: string,
  saveId: string,
  choice: OmniSkillSaveChoice,
): Promise<{ status: "saved" | "deleted" | "discarded" | "undone"; name?: string }> {
  return json(
    await authenticatedFetch(skillSaveUrl(agentId, saveId), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice }),
      retryRateLimited: true,
      replaces: `omni-skill-save:${saveId}:choice`,
    }),
  );
}

/** This month's spend on an agent's project, and what each of its tasks cost. */
export interface OmniAgentSpend {
  object: "omni_agent.spend";
  agent_id: string;
  unit: "micro_usd";
  /** UTC calendar month, `YYYY-MM`. */
  month: string;
  /** False when the agent's board isn't on, so nothing is recorded. */
  tracked: boolean;
  spent_micros: number;
  approximation_reasons: string[];
  limit_micros: number | null;
  remaining_micros: number | null;
  over_limit: boolean;
  tasks: {
    status: "ready" | "untracked";
    /** Days of this month the costs cover, counting today. */
    days: number;
    /** This month's cost of the sessions linked to each task and the tickets working on it. */
    by_task: Record<string, number>;
    /** The rest of the month, which no task's sessions spent; with the tasks it adds up to
     * `spent_micros`. */
    coordination_micros?: number;
    /** By task: what other agents paid for its sub-tasks on their boards. */
    via?: Record<string, PaidByAgent[]>;
    refreshing?: boolean;
  };
}

/** Work another agent did for a task, charged to that agent's own spend. */
export interface PaidByAgent {
  agent_id: string;
  agent_name: string;
  /** `null` until that agent's task costs are calculated. */
  micros: number | null;
}

/** "$2.50 by Authoring PRs", or "cost pending by Authoring PRs" before it's calculated. */
export function paidByLine(paid: PaidByAgent): string {
  return `${paid.micros == null ? "cost pending" : formatUsd(paid.micros)} by ${paid.agent_name}`;
}

export function omniAgentSpendQueryKey(agentId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, agentId, "spend"] as const;
}

export async function getOmniAgentSpend(
  agentId: string,
  signal?: AbortSignal,
): Promise<OmniAgentSpend> {
  return json(await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/spend`, { signal }));
}

/** `$312`, `$4.50`, or `<$0.01` for a cost too small to show in cents. */
export function formatUsd(micros: number): string {
  if (micros > 0 && micros < 10_000) return "<$0.01";
  const cents = Math.round(micros / 10_000);
  const whole = cents % 100 === 0 || cents >= 10_000;
  const dollars = whole ? Math.round(cents / 100) : cents / 100;
  return dollars.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: whole ? 0 : 2,
    maximumFractionDigits: whole ? 0 : 2,
  });
}

/** "$312 of $500 this month", or "$312 this month" with no limit. */
export function spendSummary(spend: Pick<OmniAgentSpend, "spent_micros" | "limit_micros">): string {
  const spent = formatUsd(spend.spent_micros);
  return spend.limit_micros == null
    ? `${spent} this month`
    : `${spent} of ${formatUsd(spend.limit_micros)} this month`;
}

/** Share of the limit at which the agent's owner and Managers are asked (server: `NEAR_LIMIT_PERCENT`). */
const NEAR_LIMIT_PERCENT = 80;

/** Whether this month's spend is at the limit, past the heads-up share of it, or neither. */
export function limitStatus(
  spend: Pick<OmniAgentSpend, "spent_micros" | "limit_micros" | "over_limit">,
): "at" | "near" | null {
  if (spend.limit_micros == null) return null;
  if (spend.over_limit) return "at";
  return spend.spent_micros * 100 >= spend.limit_micros * NEAR_LIMIT_PERCENT ? "near" : null;
}

/** Dollars typed in a field to micro-dollars, or null when it isn't a positive amount. */
export function parseUsdInput(text: string): number | null {
  const cleaned = text.trim().replace(/^\$/, "").replaceAll(",", "");
  if (!/^\d+(\.\d{1,2})?$/.test(cleaned)) return null;
  const micros = Math.round(Number(cleaned) * 100) * 10_000;
  return micros > 0 ? micros : null;
}

/** What deleting an agent archives, so the confirmation can name it. */
export interface OmniAgentDeletion {
  object: "omni_agent.deletion";
  sessions: number;
  automations: number;
  /** Private, unshared agents this one made, archived along with it. */
  agents: { id: string; name: string }[];
}

export async function getOmniAgentDeletion(agentId: string): Promise<OmniAgentDeletion> {
  return json(await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/deletion`));
}

/** Archive the agent and everything it owns, until it's unarchived or deleted. */
export async function deleteOmniAgent(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}`, {
      method: "DELETE",
      retryRateLimited: true,
      // Restore shares the key, so the later of the two wins.
      replaces: `omni-agent:${agentId}:deleted`,
    }),
  );
}

export async function restoreOmniAgent(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/restore`, {
      method: "POST",
      retryRateLimited: true,
      replaces: `omni-agent:${agentId}:deleted`,
    }),
  );
}

/** The caller's agents with a turn running, and the tasks their workers run. */
export interface OmniAgentsWorking {
  agents: string[];
  tasks: { project_id: string; ticket_id: string }[];
  /** Per agent id, the numbers of its own tasks waiting on the caller, oldest first. */
  needs_you?: Record<string, number[]>;
  /** Per agent id, where each of those waits, so a group's rows count a question once. */
  needs_you_asks?: Record<string, string[]>;
}

/** Its own root, so refreshing the agent list doesn't refetch it and the reverse. */
export const OMNI_AGENTS_WORKING_QUERY_KEY = ["omni-agents-working"] as const;

export async function getOmniAgentsWorking(signal?: AbortSignal): Promise<OmniAgentsWorking> {
  return json(await authenticatedFetch(`${BASE}/working`, { signal }));
}

export const DELETED_OMNI_AGENTS_QUERY_KEY = ["omni-agents", "deleted"] as const;

/** The caller's deleted agents that can still be restored, newest first. */
/** Delete the agent for good with everything archiving it covers; there's no undo. */
export async function purgeOmniAgent(agentId: string): Promise<void> {
  const res = await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/purge`, {
    method: "POST",
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
}

export async function listDeletedOmniAgents(signal?: AbortSignal): Promise<OmniAgent[]> {
  const body = await json<{ data: OmniAgent[] }>(
    await authenticatedFetch(`${BASE}/deleted`, { signal }),
  );
  return body.data;
}

/** A harness the agent's workers can run on (server: `agent_worker_harness._view`). */
export interface WorkerHarnessOption {
  harness: string;
  name: string;
  /** Whether the agent's host can start it; null when unknown or not shown to the caller. */
  ready: boolean | null;
}

export interface WorkerHarnessSetting {
  object: "omni_agent.worker_harness";
  agent_id: string;
  worker_harness: string;
  is_default: boolean;
  options: WorkerHarnessOption[];
}

export function workerHarnessQueryKey(projectId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, projectId, "worker-harness"] as const;
}

function workerHarnessPath(projectId: string): string {
  return `/v1/projects/${encodeURIComponent(projectId)}/worker-harness`;
}

export async function getWorkerHarness(
  projectId: string,
  signal?: AbortSignal,
): Promise<WorkerHarnessSetting> {
  return json(await authenticatedFetch(workerHarnessPath(projectId), { signal }));
}

/** Managers only; only workers started afterwards use it. */
export async function setWorkerHarness(
  projectId: string,
  harness: string,
): Promise<WorkerHarnessSetting> {
  return json(
    await authenticatedFetch(workerHarnessPath(projectId), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ harness }),
      retryRateLimited: true,
      replaces: `project:${projectId}:worker-harness`,
    }),
  );
}

/** A work source the agent checks for its owner, e.g. GitHub, and whether it's connected. */
export interface OmniAgentSource {
  id: string;
  name: string;
  looks_for: string;
  connected: boolean;
  via: string | null;
  how_to_connect: string | null;
  /** Why the source couldn't be checked, when its connection couldn't be read. */
  error?: string | null;
}

export function omniAgentSourcesQueryKey(agentId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, agentId, "sources"] as const;
}

/** The owner's work sources; only the agent's owner may read them. */
export async function getOmniAgentSources(
  agentId: string,
  signal?: AbortSignal,
): Promise<OmniAgentSource[]> {
  const body = await json<{ data: OmniAgentSource[] }>(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/sources`, { signal }),
  );
  return body.data;
}

/** An agent's own Slack app (server: `omnigent.omni_agents.slack_app`). */
export interface OmniAgentSlackApp {
  object: "omni_agent.slack_app";
  /** `none` until it's added, `waiting` for a Slack admin to install it, then `installed`. */
  state: "none" | "waiting" | "installed";
  handle?: string | null;
  team?: string | null;
  /** The admin's install link; only the owner and Managers get it. */
  install_url?: string | null;
  /** Whether this server can make Slack apps at all. */
  available: boolean;
  unavailable_reason: string | null;
  can_add: boolean;
}

export function omniAgentSlackAppQueryKey(agentId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, agentId, "slack-app"] as const;
}

export async function getOmniAgentSlackApp(
  agentId: string,
  signal?: AbortSignal,
): Promise<OmniAgentSlackApp> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/slack/app`, { signal }),
  );
}

/** Create the agent's Slack app; it then waits for a Slack admin to install it. */
export async function addOmniAgentToSlack(agentId: string): Promise<OmniAgentSlackApp> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/slack/app`, {
      method: "POST",
      retryRateLimited: true,
    }),
  );
}

/** Drop an app still waiting for a Slack admin, so it can be added afresh. */
export async function removeOmniAgentFromSlack(agentId: string): Promise<OmniAgentSlackApp> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/slack/app`, {
      method: "DELETE",
      retryRateLimited: true,
    }),
  );
}

/** A skill the agent saved as it learned a procedure (server: `skill_view`). */
export interface OmniAgentSkill {
  name: string;
  description: string;
  /** Epoch seconds of the last write. */
  updated_at: number;
}

/** A skill with its instructions and any extra files (server: `skill_view(full=True)`). */
export interface OmniAgentSkillDetail extends OmniAgentSkill {
  instructions: string;
  files: Record<string, string>;
}

export function omniAgentSkillsQueryKey(agentId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, agentId, "skills"] as const;
}

/** The agent's skills; anyone who can read the agent may list them. */
export async function listOmniAgentSkills(
  agentId: string,
  signal?: AbortSignal,
): Promise<OmniAgentSkill[]> {
  const body = await json<{ data: OmniAgentSkill[] }>(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/skills`, { signal }),
  );
  return body.data;
}

export async function getOmniAgentSkill(
  agentId: string,
  name: string,
  signal?: AbortSignal,
): Promise<OmniAgentSkillDetail> {
  return json(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/skills/${encodeURIComponent(name)}`,
      { signal },
    ),
  );
}

/**
 * Change a skill's description or instructions (owner and Managers). Fields left out,
 * files included, keep their saved values.
 */
export async function updateOmniAgentSkill(
  agentId: string,
  name: string,
  change: { description?: string; instructions?: string },
): Promise<OmniAgentSkill & { status: "created" | "updated" }> {
  return json(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/skills/${encodeURIComponent(name)}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(change),
        retryRateLimited: true,
        replaces: Object.keys(change).map(
          (field) => `omni-agent:${agentId}:skill:${name}:${field}`,
        ),
      },
    ),
  );
}

/** Delete a skill (owner and Managers). */
export async function deleteOmniAgentSkill(agentId: string, name: string): Promise<void> {
  const res = await authenticatedFetch(
    `${BASE}/${encodeURIComponent(agentId)}/skills/${encodeURIComponent(name)}`,
    { method: "DELETE", retryRateLimited: true },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
}

/** A saved "Don't ask again" rule on the agent (server: `standing_approval`). */
export interface OmniAgentStandingApproval {
  id: string;
  object: "standing_approval";
  agent_id: string;
  /** The person whose tasks' workers start with the rule. */
  owner: string;
  harness: "claude" | "codex";
  rule: { type: "tool" | "domain" | "command_prefix"; tool?: string; domain?: string };
  /** What the rule allows, in a few words. */
  label: string;
  /** Epoch seconds. */
  created_at: number;
  created_from_session_id: string | null;
}

export function omniAgentStandingApprovalsQueryKey(agentId: string, owner: "me" | "all") {
  return [...OMNI_AGENTS_QUERY_KEY, agentId, "standing-approvals", owner] as const;
}

/** The caller's saved rules on the agent, or everyone's for `"all"` (Managers only). */
export async function listOmniAgentStandingApprovals(
  agentId: string,
  owner: "me" | "all",
  signal?: AbortSignal,
): Promise<OmniAgentStandingApproval[]> {
  const body = await json<{ data: OmniAgentStandingApproval[] }>(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/standing-approvals?owner=${owner}`,
      { signal },
    ),
  );
  return body.data;
}

/** Revoke a saved rule: the caller's own, or anyone's for a Manager. */
export async function revokeOmniAgentStandingApproval(
  agentId: string,
  approvalId: string,
): Promise<void> {
  const res = await authenticatedFetch(
    `${BASE}/${encodeURIComponent(agentId)}/standing-approvals/${encodeURIComponent(approvalId)}`,
    { method: "DELETE", retryRateLimited: true },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
}
