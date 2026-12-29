// The "..." menu on an assistant reply's action row. It holds the rarer actions
// (Fork from here, Copy link) so the row itself stays Copy and the time.

import { Link2Icon, MoreHorizontalIcon, SplitIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";

export interface AssistantMessageMenuProps {
  /** Shown when the session can fork from this reply; omitted hides the item. */
  fork?: {
    /** Why forking is unavailable right now; the item stays listed but greyed. */
    disabledReason?: string;
    onFork: () => void;
  };
  /** Copies a link to this reply. */
  onCopyLink: () => void;
}

/** "More actions" trigger and menu for one assistant reply. */
export function AssistantMessageMenu({ fork, onCopyLink }: AssistantMessageMenuProps) {
  return (
    <DropdownMenu>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-xxs"
                aria-label="More actions"
                data-testid="assistant-message-menu"
                className="mobile-touch-target text-muted-foreground hover:text-foreground mobile-app:[&_svg]:size-4!"
              >
                <MoreHorizontalIcon size={14} />
              </Button>
            </DropdownMenuTrigger>
          </TooltipTrigger>
          <TooltipContent>
            <p>More actions</p>
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
      {/* The menu is portaled, but React still bubbles its clicks to the bubble,
          whose phone tap handler would otherwise hide the row after a choice. */}
      <DropdownMenuContent align="start" onClick={(event) => event.stopPropagation()}>
        {fork && (
          <DropdownMenuItem
            className="mobile-touch-target"
            disabled={!!fork.disabledReason}
            data-testid="fork-from-response"
            onSelect={fork.onFork}
          >
            <SplitIcon />
            {fork.disabledReason ? (
              <span className="flex flex-col whitespace-normal">
                <span>Fork from here</span>
                <span className="max-w-64 text-xs text-muted-foreground">
                  {fork.disabledReason}
                </span>
              </span>
            ) : (
              "Fork from here"
            )}
          </DropdownMenuItem>
        )}
        <DropdownMenuItem
          className="mobile-touch-target"
          data-testid="copy-message-link"
          onSelect={onCopyLink}
        >
          <Link2Icon />
          Copy link
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
