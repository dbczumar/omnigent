import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";

/** An agent's small mark in the Tasks list: Omni's starfish, or the agent's own avatar. */
export function AgentMark({
  icon,
  builtin,
  className = "size-3.5",
}: {
  icon: string | null | undefined;
  builtin: string | null | undefined;
  className?: string;
}) {
  return <AgentAvatar icon={icon} builtin={builtin} size={20} className={className} />;
}
