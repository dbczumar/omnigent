import { CornerUpLeftIcon } from "lucide-react";
import { Button } from "@/components/ui/button";

/**
 * "Send to main chat": asks the side chat's own agent to summarise the side chat and message
 * the main session. The instruction is sent hidden, so the side chat shows only that it was
 * sent; the agent's reply, including why it could not deliver, still appears as usual.
 */
export function SideChatSendToMain({ onClick, sent }: { onClick: () => void; sent: boolean }) {
  return (
    <div className="flex shrink-0 items-center justify-end gap-2 px-3 pt-2">
      {sent && (
        <span data-testid="side-chat-sent-to-main" className="text-xs text-muted-foreground">
          Sent a summary to the main chat.
        </span>
      )}
      <Button
        type="button"
        size="sm"
        variant="ghost"
        data-testid="side-chat-send-to-main"
        title="This side chat's agent will summarise it and send the summary to the main chat"
        onClick={onClick}
      >
        <CornerUpLeftIcon aria-hidden="true" className="size-3.5" />
        Send to main chat
      </Button>
    </div>
  );
}
