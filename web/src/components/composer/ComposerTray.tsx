// Trays that peek above the composer, tucked behind the top of the surface below: the
// workspace bar on the session page, or the composer card in a side chat.
import { MessageCircleQuestionMarkIcon } from "lucide-react";
import { useState } from "react";
import { readsAsCommand } from "@/components/blocks/FactoryQuestionCard";
import { Button } from "@/components/ui/button";
import { type FactoryQuestionAnswer, useFactoryQuestionAnswer } from "@/lib/factoryQuestionAnswer";
import { ComposerTray } from "./ComposerTrayFrame";

export { ComposerTray };

/**
 * The question the Lead's newest reply ends on, in full, while the owner hasn't answered it.
 * *suggested* says the composer holds the suggested answer, unedited. While the composer offers
 * to answer it, the reply's card is a stub, so the tray shows any other suggestion instead.
 */
export function FactoryQuestionTray({
  conversationId,
  question,
  suggested = false,
}: {
  /** The chat whose composer offers to answer the question, or `null` while it can't. */
  conversationId: string | null;
  question: string;
  suggested?: boolean;
}) {
  const offer = useFactoryQuestionAnswer(conversationId);
  // The offer a click sent, so a second click can't send it again; a failed send reopens the
  // question with a new offer, which shows the button again.
  const [usedOffer, setUsedOffer] = useState<FactoryQuestionAnswer | null>(null);
  const carried = offer !== undefined && !offer.repeated && offer.question === question;
  const suggestion = carried && !suggested ? offer.suggestion : null;
  const sendSuggestion =
    suggestion !== null && !readsAsCommand(suggestion) && usedOffer !== offer
      ? () => {
          if (offer?.send(suggestion)) setUsedOffer(offer);
        }
      : undefined;
  return (
    <ComposerTray
      wrap
      data-testid="composer-factory-question-tray"
      icon={<MessageCircleQuestionMarkIcon className="size-3.5 shrink-0" aria-hidden="true" />}
    >
      The Lead asked a question: <strong className="font-semibold">{question}</strong>
      {suggested && (
        <span
          data-testid="composer-factory-suggestion-note"
          className="block text-muted-foreground"
        >
          Its suggested answer is filled in below. Send it as it is, or edit it.
        </span>
      )}
      {suggestion !== null && (
        <span
          data-testid="composer-factory-suggestion"
          className="mt-0.5 flex items-start gap-2 text-muted-foreground"
        >
          <span className="min-w-0 flex-1">
            <span className="font-medium text-foreground">Suggested answer:</span> {suggestion}
          </span>
          {sendSuggestion && (
            <Button
              type="button"
              size="xs"
              variant="outline"
              data-testid="factory-question-use-suggestion"
              onClick={sendSuggestion}
            >
              Use this
            </Button>
          )}
        </span>
      )}
    </ComposerTray>
  );
}
