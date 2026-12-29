import { BotIcon } from "lucide-react";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { PixelOmni } from "@/components/pixelAvatars";
import { cn } from "@/lib/utils";
import { AGENT_AVATARS } from "@/shell/newSessionHome/pixelAvatarPool";

/**
 * An agent's own mark: Omni's starfish, else the pixel avatar the server stored as its
 * icon. A plain bot stands in when an older server sends no icon it knows.
 */
export function AgentAvatar({
  icon,
  builtin,
  size,
  className,
  animated = false,
}: {
  icon: string | null | undefined;
  /** Lets Omni keep its starfish from servers that don't send an icon. */
  builtin?: string | null;
  /** Pixel size; *className* sizes it too. */
  size: number;
  className?: string;
  animated?: boolean;
}) {
  if (icon === "starfish" || (!icon && builtin === "omni")) {
    return <img src={starfishIcon} alt="" className={cn("shrink-0", className)} />;
  }
  const avatar = icon && Object.hasOwn(AGENT_AVATARS, icon) ? AGENT_AVATARS[icon] : undefined;
  if (!avatar) {
    return (
      <BotIcon className={cn("shrink-0 text-muted-foreground", className)} aria-hidden="true" />
    );
  }
  return (
    <PixelOmni
      avatar={avatar}
      size={size}
      animated={animated}
      background={false}
      decorative
      className={cn("shrink-0", className)}
    />
  );
}
