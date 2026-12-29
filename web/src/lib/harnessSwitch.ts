// Switching a session to another built-in agent (harness) mid-thread. The server
// appends a `session.harness.switched` resource event to the transcript and
// publishes it live; this module sends the switch and reads that event back.

import { apiErrorFromResponse } from "@/lib/apiError";
import { authenticatedFetch } from "@/lib/identity";

/** The `event_type` the server stamps on a harness-switch transcript item. */
export const HARNESS_SWITCHED_EVENT_TYPE = "session.harness.switched";

/** The server's reply to a successful switch, in camelCase. */
export interface SwitchHarnessResult {
  sessionId: string;
  agentId: string;
  agentName: string;
  previousAgentName: string | null;
  harnessLabel: string;
  previousHarnessLabel: string | null;
  itemId: string | null;
}

interface SwitchHarnessWire {
  session_id: string;
  agent_id: string;
  agent_name: string;
  previous_agent_name: string | null;
  harness_label: string;
  previous_harness_label: string | null;
  item_id: string | null;
}

/**
 * Switch a session to another built-in agent, e.g. `"codex-native"`.
 *
 * Rejects with an `ApiError` carrying the server's status: 403 for a non-owner,
 * 404 for an unknown agent, 400 for an invalid target, and 409 when the running
 * turn did not end within a minute.
 */
export async function switchSessionHarness(
  sessionId: string,
  agentId: string,
): Promise<SwitchHarnessResult> {
  const res = await authenticatedFetch(
    `/v1/sessions/${encodeURIComponent(sessionId)}/switch-harness`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent_id: agentId }),
      retryRateLimited: true,
      replaces: `session:${sessionId}:harness`,
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  const wire = (await res.json()) as SwitchHarnessWire;
  return {
    sessionId: wire.session_id,
    agentId: wire.agent_id,
    agentName: wire.agent_name,
    previousAgentName: wire.previous_agent_name,
    harnessLabel: wire.harness_label,
    previousHarnessLabel: wire.previous_harness_label,
    itemId: wire.item_id,
  };
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

/**
 * Read the from/to harness names from a persisted or live harness-switch item.
 * Prefers the display labels ("Claude Code", "Codex") and falls back to the
 * agent names. Null for any other item.
 */
export function readHarnessSwitch(item: Record<string, unknown>): {
  from: string;
  to: string;
  carried: boolean;
} | null {
  // Keyed on the event type alone: the server records this item with its
  // resource_type set to "harness", not the session.
  if (item.type !== "resource_event" || item.event_type !== HARNESS_SWITCHED_EVENT_TYPE) {
    return null;
  }
  const resource = item.resource;
  if (!resource || typeof resource !== "object") return null;
  const fields = resource as Record<string, unknown>;
  const from = nonEmptyString(fields.from_label) ?? nonEmptyString(fields.from_agent_name);
  const to = nonEmptyString(fields.to_label) ?? nonEmptyString(fields.to_agent_name);
  if (from === null || to === null) return null;
  // Older items predate the flag; the server carried the thread for them.
  return { from, to, carried: fields.carry_history !== false };
}
