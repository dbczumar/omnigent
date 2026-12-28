import { BotIcon } from "lucide-react";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import type { OmniAgent } from "@/lib/omniAgentsApi";

/** An agent's mark at greeting size: Omni's starfish, or a plain bot for other agents. */
export function AgentIcon({ agent }: { agent: Pick<OmniAgent, "icon"> }) {
  return agent.icon === "starfish" ? (
    <img src={starfishIcon} alt="" className="size-12" />
  ) : (
    <BotIcon className="size-11 text-muted-foreground" aria-hidden="true" />
  );
}
