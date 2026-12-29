import { BotIcon } from "lucide-react";

import starfishIcon from "@/assets/omnigent-starfish-icon.png";

/** An agent's small mark in the Tasks list: Omni's starfish, or a plain bot. */
export function AgentMark({ builtin }: { builtin: string | null | undefined }) {
  return builtin === "omni" ? (
    <img src={starfishIcon} alt="" className="size-3.5 shrink-0" />
  ) : (
    <BotIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
  );
}
