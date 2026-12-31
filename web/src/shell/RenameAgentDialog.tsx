import { AGENT_NAME_MAX_CHARS, useRenameAgent } from "@/components/omniAgents/useRenameAgent";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { RenameDialog } from "./RenameSessionDialog";

/** Renames an agent from a dialog: its nav menu and its chat's header menu. */
export function RenameAgentDialog({
  agent,
  open,
  onOpenChange,
  inputTestId = "rename-agent-input",
}: {
  agent: OmniAgent;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  inputTestId?: string;
}) {
  const rename = useRenameAgent();
  return (
    <RenameDialog
      name={agent.name}
      open={open}
      onOpenChange={onOpenChange}
      title="Rename agent"
      label="Agent name"
      maxLength={AGENT_NAME_MAX_CHARS}
      pending={rename.isPending}
      onRename={(name) => rename.mutate({ agent, name })}
      inputTestId={inputTestId}
    />
  );
}
