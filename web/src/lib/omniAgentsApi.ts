// Client for `/v1/omni-agents` (`omnigent/server/routes/omni_agents.py`).
// An agent is backed by a hidden project (agent id = project id); the built-in
// Omni is created on first read. Each person has one thread per agent: a chat
// in the agent's project labeled with the agent id.

import { authenticatedFetch } from "./identity";
import type { Ticket } from "./factoryApi";
import { apiErrorFromResponse } from "./apiError";
import { timezoneRequestHeaders } from "./timezones";

export interface OmniAgent {
  object: "omni_agent";
  id: string;
  project_id: string;
  /** The backing project's name, which the composer's `?project=` resolves. */
  name: string;
  description: string;
  instructions: string;
  /** `"omni"` for the built-in chief of staff, else null. */
  builtin: string | null;
  owner: string | null;
  /** People the owner shared the agent with as Managers. */
  managers?: string[];
  /** Whose credentials the agent's work runs as; defaults to the owner, who alone sets it. */
  identity?: string | null;
  /** The caller's access: `"owner"`, or `"manager"`, `"editor"` or `"viewer"` when shared. */
  access?: string;
  /** Another person's agent, shared with the caller. */
  shared?: boolean;
  /** Pixel-avatar name: `"starfish"` for Omni, else one from the avatar pool. */
  icon: string;
  /** Harness the agent's workers run on, when one is set. */
  worker_harness: string | null;
  /** The model new chats and workers start on, or null for the harness's own pick. */
  model?: string | null;
  /** The effort new chats and workers start on, or null for the harness's own. */
  effort?: string | null;
  /** The host the agent's board runs on, when one is set. */
  host_id?: string | null;
  /** `"managed"` when the agent runs on sandboxes rather than a host. */
  host_type?: string | null;
  /** The agent that made this one, when an agent did. */
  created_by?: string | null;
  promoted?: boolean;
  /** The agent this one nests under in the nav, or null at the top level. */
  parent_id?: string | null;
  /** Made by an agent and not opened yet. */
  is_new?: boolean;
  /** Still on its placeholder name, which its first turn replaces. */
  unnamed?: boolean;
  /** Started by the New agent composer ahead of its first message; unlisted until sent. */
  warm?: boolean;
  /** The monthly spend limit in micro-dollars, or null for no limit. */
  monthly_limit_micros?: number | null;
  /** When the agent was archived, for one in Settings › Archived. */
  deleted_at?: number | null;
  /** A transfer waiting for its recipient to set the identity; it runs as the owner until then. */
  transfer?: OmniAgentPendingTransfer | null;
  /** Finished transfers, oldest first. */
  transfers?: OmniAgentTransfer[];
  created_at: number;
  updated_at: number;
}

export interface OmniAgentPendingTransfer {
  to: string;
  by: string | null;
  at: number | null;
}

export interface OmniAgentTransfer {
  from: string;
  to: string;
  by: string | null;
  at: number | null;
  /** When the recipient set the identity and took the agent over. */
  identity_set_at: number;
}

export interface OmniAgentThread {
  agent_id: string;
  conversation_id: string | null;
  claimed?: boolean;
}

/** Chat label naming the agent a thread belongs to (server: `THREAD_LABEL_KEY`). */
export const OMNI_AGENT_THREAD_LABEL = "omni_agent_thread";

/** Server-set label on a person's chat about one task: its ticket id (server: `TASK_CHAT_LABEL_KEY`). */
export const OMNI_AGENT_TASK_CHAT_LABEL = "omni_agent_task_chat";

/**
 * The agent a chat talks with: the thread's label, or for a chat about one task, its project
 * (an agent's id is its project's). Null for any other chat.
 */
export function agentOfChat(
  labels: Record<string, string> | null | undefined,
  projectId: string | null | undefined,
): string | null {
  const thread = labels?.[OMNI_AGENT_THREAD_LABEL];
  if (thread) return thread;
  return labels?.[OMNI_AGENT_TASK_CHAT_LABEL] && projectId ? projectId : null;
}

export interface OmniAgentTaskChat {
  agent_id: string;
  ticket_id: string;
  conversation_id: string | null;
  claimed?: boolean;
}

/** The caller's chat about the task *ticketId* on the agent's board, or null before its first open. */
export async function getOmniAgentTaskChat(
  agentId: string,
  ticketId: string,
): Promise<OmniAgentTaskChat> {
  return json(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/tasks/${encodeURIComponent(ticketId)}/chat`,
    ),
  );
}

/** The caller's chat about a task, as opening it leaves it. */
export interface OmniAgentTaskChatOpened extends OmniAgentTaskChat {
  /** Whether this open started it. */
  created: boolean;
  /** The thread's host and folder, for the chat's runner; null when the thread has none. */
  launch: { host_id: string; workspace: string } | null;
}

/**
 * Open the caller's chat about the task *ticketId*: on a first open the server starts it as
 * their thread with the agent is, so the click waits on one request. `conversation_id` is
 * null while they have no thread with the agent. Its runner is the caller's to start.
 */
export async function openOmniAgentTaskChat(
  agentId: string,
  ticketId: string,
): Promise<OmniAgentTaskChatOpened> {
  return json(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/tasks/${encodeURIComponent(ticketId)}/chat`,
      { method: "POST", headers: timezoneRequestHeaders(), retryRateLimited: true },
    ),
  );
}

/** A task the person files from Tasks › New task onto one of their agents' boards. */
export interface NewOmniAgentTask {
  title: string;
  description: string;
  /** An ISO day, or null for none. */
  targetDate: string | null;
  /** Left out, or "none", for no priority. */
  priority?: string;
}

/**
 * File *task* on the agent's board as the agent files its own tasks: the server labels it
 * as a task and assigns it to the agent's back office, which starts working it. Returns the
 * new ticket.
 */
export async function fileOmniAgentTask(agentId: string, task: NewOmniAgentTask): Promise<Ticket> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: task.title,
        description: task.description,
        target_date: task.targetDate,
        ...(task.priority && task.priority !== "none" ? { priority: task.priority } : {}),
      }),
      // A new task only adds, so one the rate limiter refused waits out the limit and is sent again.
      retryRateLimited: true,
    }),
  );
}

/**
 * Make the new chat *conversationId* the caller's chat about *ticketId*. When one already
 * exists it wins and *conversationId* is archived; the reply names the chat to open.
 */
export async function claimOmniAgentTaskChat(
  agentId: string,
  ticketId: string,
  conversationId: string,
): Promise<OmniAgentTaskChat> {
  return json(
    await authenticatedFetch(
      `${BASE}/${encodeURIComponent(agentId)}/tasks/${encodeURIComponent(ticketId)}/chat`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conversation_id: conversationId }),
        retryRateLimited: true,
        replaces: `omni-agent:${agentId}:task-chat:${ticketId}`,
      },
    ),
  );
}

export const OMNI_AGENTS_QUERY_KEY = ["omni-agents"] as const;

/** Label on a ticket that is a task someone gave an agent (server: `TASK_LABEL_KEY`). */
export const OMNI_TASK_LABEL = "omni-task";

const BASE = "/v1/omni-agents";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as T;
}

/** Omni first, then the caller's own agents, then the agents shared with them. */
export async function listOmniAgents(signal?: AbortSignal): Promise<OmniAgent[]> {
  const body = await json<{ data: OmniAgent[] }>(await authenticatedFetch(BASE, { signal }));
  return body.data;
}

/** Save the caller's own agents' sidebar order; Omni stays first and isn't ranked. */
export async function saveOmniAgentOrder(ids: string[]): Promise<void> {
  const res = await authenticatedFetch(`${BASE}/order`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ordered_agent_ids: ids }),
    retryRateLimited: true,
    // A later move sends the whole order, so it supersedes this one.
    replaces: "omni-agents:me:order",
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
}

/** The new-agent chat: nothing is created until its first message is sent. */
export const NEW_AGENT_PARAM = "new-agent";
export const NEW_AGENT_CHAT_PATH = `/?${NEW_AGENT_PARAM}=1`;

/** With no name the server names the agent "New agent" and it renames itself on its first turn. */
export async function createOmniAgent(input: {
  name?: string;
  description?: string;
  instructions?: string;
  /** A name the person typed before the first message, which the agent keeps. */
  chosen_name?: string;
  /** An avatar the person picked before the first message, kept the same way. */
  icon?: string;
  /** Started before the first message, so its session is up by send. */
  warm?: boolean;
  /** The native harness picked before the first message; its settings show it. */
  worker_harness?: string;
  /** The agent picked for that harness; the agent's chats start on it. */
  chat_agent_id?: string;
  /** The model picked before the first message; the agent's chats and workers start on it. */
  model?: string;
  /** The effort picked the same way. */
  effort?: string;
}): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(BASE, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      retryRateLimited: true,
    }),
  );
}

/** Ends a warm start as its first message goes out, so the agent is listed. */
export async function claimWarmOmniAgent(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/claim-warm`, {
      method: "POST",
      retryRateLimited: true,
    }),
  );
}

/**
 * Deletes a warm start nobody sent to. The server keeps it once it has a person's message,
 * so a send racing this is safe. *keepalive* lets it outlive a page being closed.
 */
export async function discardWarmOmniAgent(
  agentId: string,
  { keepalive = false }: { keepalive?: boolean } = {},
): Promise<void> {
  await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/discard-warm`, {
    method: "POST",
    keepalive,
    retryRateLimited: true,
  });
}

/** With *peek*, only reads the thread: opening it also turns the agent on and arms its check-in. */
export async function getOmniAgentThread(
  agentId: string,
  { peek = false }: { peek?: boolean } = {},
): Promise<OmniAgentThread> {
  // The time zone is kept on the thread, so the agent reads today's date as the person does.
  const query = peek ? "?peek=true" : "";
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/thread${query}`, {
      headers: timezoneRequestHeaders(),
    }),
  );
}

/**
 * Make *conversationId* the caller's thread with the agent. When a thread
 * already exists it wins and *conversationId* is archived; the reply names
 * the thread to open.
 */
export async function claimOmniAgentThread(
  agentId: string,
  conversationId: string,
): Promise<OmniAgentThread> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/thread`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", ...timezoneRequestHeaders() },
      body: JSON.stringify({ conversation_id: conversationId }),
      retryRateLimited: true,
      replaces: `omni-agent:${agentId}:thread`,
    }),
  );
}

/**
 * Turn on the board of an agent the caller owns, with its Lead, so work filed there gets
 * picked up. A no-op for an agent that's already on.
 */
export async function activateOmniAgent(agentId: string): Promise<{ id: string }> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/activate`, {
      method: "POST",
      retryRateLimited: true,
    }),
  );
}

/** Move an agent another agent made to the top level of the caller's nav. */
export async function promoteOmniAgent(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/promote`, {
      method: "POST",
      retryRateLimited: true,
    }),
  );
}

export async function getOmniAgent(agentId: string, signal?: AbortSignal): Promise<OmniAgent> {
  return json(await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}`, { signal }));
}

/** Rename an agent, change its description or set its monthly limit (owner and Managers). */
export async function updateOmniAgent(
  agentId: string,
  patch: {
    name?: string;
    description?: string;
    instructions?: string;
    icon?: string;
    /** Micro-dollars; null removes the limit. */
    monthly_limit_micros?: number | null;
    /** The model new chats and workers start on; null returns to the harness's pick. */
    model?: string | null;
    /** The effort new chats and workers start on; null clears it. */
    effort?: string | null;
  },
): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
      retryRateLimited: true,
      replaces: Object.keys(patch).map((field) => `omni-agent:${agentId}:${field}`),
    }),
  );
}

/** Offer the agent to another person; only its owner can. It runs as them once they accept. */
export async function transferOmniAgent(agentId: string, to: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/transfer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ to, kind: "person" }),
      retryRateLimited: true,
      replaces: `omni-agent:${agentId}:transfer`,
    }),
  );
}

/** Withdraw a transfer its recipient hasn't taken up. */
export async function cancelOmniAgentTransfer(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/transfer`, {
      method: "DELETE",
      retryRateLimited: true,
      replaces: `omni-agent:${agentId}:transfer`,
    }),
  );
}

/** As the transfer's recipient, take the agent over: new work runs as the caller. */
export async function setOmniAgentIdentity(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/identity`, {
      method: "POST",
      retryRateLimited: true,
    }),
  );
}

/** Archive the caller's Omni thread and restore Omni's defaults. */
export async function resetOmni(): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/omni/reset`, { method: "POST", retryRateLimited: true }),
  );
}

/** The agent's Settings page. */
export function omniAgentSettingsPath(agentId: string): string {
  return `/agents/${encodeURIComponent(agentId)}`;
}

/** Whether the caller may chat with the agent: anyone but a Viewer of a shared one. */
export function canChatWithOmniAgent(agent: Pick<OmniAgent, "access">): boolean {
  return agent.access !== "viewer";
}

/** Whether the caller may change the agent's settings: its owner and Managers. */
export function canEditOmniAgent(agent: Pick<OmniAgent, "access">): boolean {
  return agent.access === undefined || agent.access === "owner" || agent.access === "manager";
}

/** Where a click on an agent goes: its thread, or a new chat in its project. */
export function agentDestination(agent: OmniAgent, conversationId: string | null): string {
  if (conversationId) return `/c/${encodeURIComponent(conversationId)}`;
  const project = `/?project=${encodeURIComponent(agent.name)}`;
  // Someone else's agent isn't among the viewer's projects, so name it by id.
  return agent.shared ? `${project}&agent=${encodeURIComponent(agent.id)}` : project;
}

/** Whether the caller owns the agent, the only one who may delete it for good. */
export function ownsOmniAgent(agent: Pick<OmniAgent, "access" | "shared">): boolean {
  return !agent.shared && (agent.access === undefined || agent.access === "owner");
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

/** A skill write waiting for the caller's OK: the change as the agent wrote it. */
export interface OmniSkillSave {
  id: string;
  name: string;
  /** `delete` asks to remove the skill; `save` to create or change it. */
  action: "save" | "delete";
  description: string | null;
  instructions: string | null;
  files: string[];
  removed_files: string[];
  /** How the person answered it; absent while it waits. */
  status?: "saved" | "deleted" | "discarded";
}

export type OmniSkillSaveChoice = "everyone" | "discard";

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
): Promise<{ status: "saved" | "deleted" | "discarded"; name?: string }> {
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
