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
 * as a task and assigns it to the agent, which starts working it. Returns the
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

export * from "./omniAgentExtrasApi";
