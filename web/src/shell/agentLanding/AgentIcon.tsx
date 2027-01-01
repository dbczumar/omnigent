import type { ReactNode } from "react";

export interface AgentIconAgent {
  icon: string | null;
  builtin: string | null;
}

/**
 * An agent's mark at greeting size. The avatar itself comes from the caller, so the landing
 * stays independent of the agent avatar module.
 */
export function AgentIcon({
  agent,
  renderAvatar,
}: {
  agent: AgentIconAgent;
  renderAvatar: (agent: AgentIconAgent, size: number) => ReactNode;
}) {
  return (
    <span className="inline-flex size-12 items-center justify-center">
      {renderAvatar(agent, 48)}
    </span>
  );
}
