import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import type { OmniAgent } from "@/lib/omniAgentsApi";

/** An agent's mark at greeting size: Omni's starfish, or the agent's own avatar. */
export function AgentIcon({ agent }: { agent: Pick<OmniAgent, "icon" | "builtin"> }) {
  return <AgentAvatar icon={agent.icon} builtin={agent.builtin} size={48} className="size-12" />;
}
