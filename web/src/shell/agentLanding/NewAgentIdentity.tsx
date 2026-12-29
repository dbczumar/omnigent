import { useState } from "react";
import { PencilIcon, PlusIcon } from "lucide-react";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentIconPalette } from "@/components/omniAgents/AgentIconPalette";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { InlineRenameInput } from "../InlineRenameInput";

/** The server's limit on an agent's name. */
const AGENT_NAME_MAX_CHARS = 120;

/**
 * The new-agent chat's tile: the nested-agent "+" until the person picks an avatar
 * for the agent their first message makes.
 */
export function NewAgentIconTile({
  icon,
  onPick,
  disabled,
}: {
  icon: string | null;
  onPick: (icon: string) => void;
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={icon ? `Agent icon: ${icon}. Change it` : "Pick the agent's icon"}
          data-testid="new-agent-icon"
          disabled={disabled}
          className={cn(
            "flex size-14 cursor-pointer items-center justify-center rounded-xl transition-colors disabled:cursor-default",
            icon ? "bg-muted" : "bg-tag-pink",
          )}
        >
          {icon ? (
            <AgentAvatar icon={icon} size={40} className="size-10" />
          ) : (
            <PlusIcon className="size-6 text-brand-accent" />
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="center" collisionPadding={8} className="w-auto p-1">
        <AgentIconPalette
          value={icon}
          testId="new-agent-icon-palette"
          onPick={(next) => {
            onPick(next);
            setOpen(false);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}

/**
 * The new-agent chat's heading, renamed in place like a session's title. Left alone,
 * the agent names itself; a name typed here is the one it keeps.
 */
export function NewAgentNameHeading({
  name,
  onChange,
  disabled,
}: {
  name: string | null;
  onChange: (name: string | null) => void;
  disabled: boolean;
}) {
  const [editing, setEditing] = useState(false);
  if (editing) {
    return (
      <InlineRenameInput
        initialValue={name ?? ""}
        ariaLabel="Agent name"
        testId="new-agent-name-input"
        maxLength={AGENT_NAME_MAX_CHARS}
        onCommit={(next) => {
          onChange(next.trim() || null);
          setEditing(false);
        }}
        onCancel={() => setEditing(false)}
        className={cn(
          // The heading's own size, so editing doesn't move the greeting.
          "w-80 max-w-full rounded-sm bg-transparent px-1 text-center outline-none",
          "focus-visible:ring-1 focus-visible:ring-ring/60",
        )}
      />
    );
  }
  return (
    <button
      type="button"
      data-testid="new-agent-name"
      // Its text names it, so the heading still reads as the agent's name.
      title="Rename"
      disabled={disabled}
      onClick={() => setEditing(true)}
      className="group/name relative inline-flex max-w-full cursor-pointer items-center rounded text-inherit hover:underline focus-visible:underline focus-visible:outline-none disabled:cursor-default disabled:no-underline"
    >
      <span className="min-w-0 truncate">{name ?? "New agent"}</span>
      <PencilIcon
        aria-hidden="true"
        className="absolute -right-6 size-4 text-muted-foreground opacity-0 transition-opacity group-hover/name:opacity-100 group-focus-visible/name:opacity-100"
      />
    </button>
  );
}
