// Client for `/v1/omni-agents` (`omnigent/server/routes/omni_agents.py`).
// An agent is backed by a hidden project (agent id = project id); the built-in
// Omni is created on first read. Each person has one thread per agent: a chat
// in the agent's project labeled with the agent id.

import { authenticatedFetch } from "./identity";
import { apiErrorFromResponse } from "./apiError";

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
  icon: "starfish" | null;
  /** Harness the agent's workers run on, when one is set. */
  worker_harness: string | null;
  /** The agent that made this one, when an agent did. */
  created_by?: string | null;
  promoted?: boolean;
  /** The agent this one nests under in the nav, or null at the top level. */
  parent_id?: string | null;
  /** Made by an agent and not opened yet. */
  is_new?: boolean;
  created_at: number;
  updated_at: number;
}

export interface OmniAgentThread {
  agent_id: string;
  conversation_id: string | null;
  claimed?: boolean;
}

/** Chat label naming the agent a thread belongs to (server: `THREAD_LABEL_KEY`). */
export const OMNI_AGENT_THREAD_LABEL = "omni_agent_thread";

export const OMNI_AGENTS_QUERY_KEY = ["omni-agents"] as const;

const BASE = "/v1/omni-agents";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as T;
}

/** Omni first, then the caller's own agents. */
export async function listOmniAgents(signal?: AbortSignal): Promise<OmniAgent[]> {
  const body = await json<{ data: OmniAgent[] }>(await authenticatedFetch(BASE, { signal }));
  return body.data;
}

export async function createOmniAgent(input: {
  name: string;
  description?: string;
  instructions?: string;
}): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(BASE, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export async function getOmniAgentThread(agentId: string): Promise<OmniAgentThread> {
  return json(await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/thread`));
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
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: conversationId }),
    }),
  );
}

/** Move an agent another agent made to the top level of the caller's nav. */
export async function promoteOmniAgent(agentId: string): Promise<OmniAgent> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(agentId)}/promote`, { method: "POST" }),
  );
}
