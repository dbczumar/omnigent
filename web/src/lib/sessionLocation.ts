// Where a session runs, as its rows and cards name it. A leaf module, so the agent cards
// can use it without importing the shell's row components.

import type { Conversation } from "@/hooks/useConversations";
import type { Host } from "@/hooks/useHosts";
import { sandboxOptionLabel } from "@/lib/capabilities";

/** Where a session runs: local machine, a sandbox provider, or the host's name (id while unresolved). */
export function sessionLocationLabel(
  conversation: Pick<Conversation, "host_id">,
  hostsById: ReadonlyMap<string, Host>,
): string {
  if (!conversation.host_id) return "Local machine";
  const host = hostsById.get(conversation.host_id);
  return host?.sandbox_provider
    ? sandboxOptionLabel(host.sandbox_provider)
    : (host?.name ?? conversation.host_id);
}
