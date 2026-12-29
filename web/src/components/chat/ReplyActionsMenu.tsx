// A reply's "..." menu: the actions that don't need a button of their own on its row.

import { EllipsisIcon, Link2Icon, SplitIcon } from "lucide-react";

import { SessionActionMenuItem } from "@/components/SessionActionMenuItem";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { showToast } from "@/components/ui/toast";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { useOmnigentAnalytics } from "@/lib/analytics";
import { copyText } from "@/lib/clipboard";
import { buildMessageDeepLink } from "@/lib/messageDeepLink";

function copyReplyLink(responseId: string): void {
  // The menu closes on select, so a toast carries the result.
  copyText(buildMessageDeepLink(responseId)).then(
    () => showToast(<span className="text-ui">Link copied</span>, { duration: 1500 }),
    (error: unknown) => {
      console.warn("Failed to copy message link", error);
      showToast(<span className="text-ui">Couldn't copy the link</span>);
    },
  );
}

interface ReplyActionsMenuProps {
  responseId: string;
  /** Left out when the reply can't be forked; a `disabledReason` keeps it listed but off. */
  fork?: { disabledReason?: string; open: () => void };
}

export function ReplyActionsMenu({ responseId, fork }: ReplyActionsMenuProps) {
  const isMobile = useIsMobileViewport();
  const { trackClick } = useOmnigentAnalytics();
  return (
    // Non-modal on a phone: a modal menu leaves itself as the only touch target, and
    // browsers snap nearby outside taps onto it instead of dismissing it.
    <DropdownMenu modal={!isMobile}>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-xxs"
          aria-label="More actions"
          data-testid="reply-actions-menu"
          className="mobile-touch-target text-muted-foreground hover:text-foreground mobile-app:[&_svg]:size-4!"
        >
          <EllipsisIcon />
        </Button>
      </DropdownMenuTrigger>
      {/* Clicks bubble through React to the message, where a phone tap hides its actions. */}
      <DropdownMenuContent collisionPadding={8} onClick={(event) => event.stopPropagation()}>
        {fork && (
          <SessionActionMenuItem
            className="mobile-touch-target"
            data-testid="fork-from-response"
            disabledReason={fork.disabledReason}
            onSelect={() => {
              trackClick("chat.message.fork", "button");
              fork.open();
            }}
          >
            <SplitIcon className="size-3.5" />
            Fork from here
          </SessionActionMenuItem>
        )}
        <SessionActionMenuItem
          className="mobile-touch-target"
          data-testid="copy-message-link"
          onSelect={() => copyReplyLink(responseId)}
        >
          <Link2Icon className="size-3.5" />
          Copy link
        </SessionActionMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
