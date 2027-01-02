// Deletions an agent asked the person to confirm. The delete tools return at once; only the
// person's answer here deletes the goal or skill.

import { apiErrorFromResponse } from "./apiError";
import { authenticatedFetch } from "./identity";

const BASE = "/v1/delete-confirmations";

export const DELETE_CONFIRMATIONS_QUERY_KEY = ["omni-delete-confirmations"] as const;

export type DeleteConfirmationTarget = "goal" | "skill";
export type DeleteConfirmationStatus = "pending" | "deleted" | "kept" | "withdrawn";
export type DeleteConfirmationDecision = "approve" | "deny";

export interface DeleteConfirmation {
  id: string;
  target: DeleteConfirmationTarget;
  target_id: string;
  name: string;
  agent_id: string | null;
  session_id: string | null;
  status: DeleteConfirmationStatus;
  created_at: number;
}

export function deleteConfirmationQueryKey(id: string) {
  return [...DELETE_CONFIRMATIONS_QUERY_KEY, id] as const;
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as T;
}

/** The caller's confirmations still waiting on them. */
export async function listDeleteConfirmations(): Promise<DeleteConfirmation[]> {
  const body = await json<{ data: DeleteConfirmation[] }>(await authenticatedFetch(BASE));
  return body.data;
}

/** One of the caller's confirmations; anyone else's is a 404. */
export async function getDeleteConfirmation(id: string): Promise<DeleteConfirmation> {
  return json(await authenticatedFetch(`${BASE}/${encodeURIComponent(id)}`));
}

export async function decideDeleteConfirmation(
  id: string,
  decision: DeleteConfirmationDecision,
): Promise<DeleteConfirmation> {
  return json(
    await authenticatedFetch(`${BASE}/${encodeURIComponent(id)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
      retryRateLimited: true,
      replaces: `omni-delete-confirmation:${id}:decision`,
    }),
  );
}
