import { BotIcon } from "lucide-react";

import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { cn } from "@/lib/utils";

/** An agent's small mark in the Tasks list: Omni's starfish, or a plain bot. */
export function AgentMark({
  builtin,
  className = "size-3.5",
}: {
  builtin: string | null | undefined;
  className?: string;
}) {
  return builtin === "omni" ? (
    <img src={starfishIcon} alt="" className={cn("shrink-0", className)} />
  ) : (
    <BotIcon className={cn("shrink-0 text-muted-foreground", className)} aria-hidden="true" />
  );
}
