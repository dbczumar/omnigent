// The ticket's open ask. For someone it waits on: the question, who asked and when,
// and its structured choices as one-click answers. Other responders stay explicitly named.
// An answer is an ordinary comment; the server decides whether it answers the ask.
// A long question folds behind Show more, which shows the whole comment that raised it.

import { useId, useState, type ReactNode } from "react";
import { HandIcon } from "lucide-react";
import type { UseMutationResult } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { writeErrorMessage, type IdentityPage, type TicketAsk } from "@/lib/factoryApi";
import { cn } from "@/lib/utils";
import { SessionUpdatedLabel } from "@/shell/sessionRowMeta";
import type { LoadedTicketPullRequests } from "./FactoryTicketPullRequests";
import { TicketMarkdown } from "./FactoryTicketMarkdown";
import { rolesBySession } from "./FactoryTicketRoles";
import { askAudience, askAttentionText } from "./factoryTicketDecision";
import { personLabel, questionForViewer } from "./factoryTicketLabels";

const QUESTION_REASON = "question";
const NO_PULL_REQUESTS: LoadedTicketPullRequests = { urls: [], complete: false };
/** Asks raised before the server kept whole questions were cut at this many code points
 * (`LEGACY_ASK_QUESTION_MAX_CHARS`). */
const LEGACY_STORED_QUESTION_LIMIT = 500;
/** Longest question a card shows before Show more, in code points; a longer one ends at a word. */
const FOLDED_QUESTION_LIMIT = 500;
/** Furthest the fold backs up to end at a word, so text without spaces (CJK, a URL) still shows. */
const FOLD_WORD_BACKOFF_MAX = 40;

/** Characters as the server counts them: Unicode code points, not UTF-16 units. */
function codePointLength(text: string): number {
  return Array.from(text).length;
}

/** Whether the server's copy of a question may have been cut: only an older ask at the old cap. */
export function storedQuestionMayBeCut(question: string | null | undefined): boolean {
  return codePointLength(question ?? "") === LEGACY_STORED_QUESTION_LIMIT;
}

/** A long question cut to the fold, at a word when one is near, or `null` when it all fits. */
function foldedAtWord(text: string): string | null {
  const points = Array.from(text);
  if (points.length <= FOLDED_QUESTION_LIMIT) return null;
  let head = points.slice(0, FOLDED_QUESTION_LIMIT - 1).join("");
  if (!/\s/.test(points[FOLDED_QUESTION_LIMIT - 1])) {
    const lastBreak = head.search(/\s\S*$/);
    if (lastBreak > 0 && codePointLength(head.slice(lastBreak)) <= FOLD_WORD_BACKOFF_MAX) {
      head = head.slice(0, lastBreak);
    }
  }
  return head.replace(/[\s.,;:]+$/, "");
}

/**
 * The question as the server stored it, then, behind Show more, the whole comment that
 * raised it. A stored question at the server's limit may have been cut, so it can expand
 * even before that comment has loaded, and then it says the rest isn't loaded.
 */
function FoldedQuestion({
  stored,
  whole,
  cut,
  render,
}: {
  stored: string;
  whole: string | null;
  /** Whether the server's copy reached its limit, so the question may continue. */
  cut: boolean;
  render: (text: string, incompleteAt: number | undefined) => ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const contentId = useId();
  // A whole question still folds when long, at a word, so the card stays readable.
  const folded = cut ? null : foldedAtWord(stored);
  const more = folded !== null || (whole !== null ? whole !== stored : cut);
  const shown = expanded
    ? (whole ?? stored)
    : folded !== null
      ? `${folded}…`
      : more && stored
        ? `${stored}…`
        : stored;
  const incompleteAt =
    !expanded && folded !== null
      ? folded.length
      : cut && !(expanded && whole !== null)
        ? stored.length
        : undefined;
  return (
    <div className="flex flex-col items-start gap-1">
      {/* Remounts on each toggle, so the longer text doesn't linger after Show less. */}
      <div id={contentId} key={expanded ? "whole" : "stored"} className="w-full min-w-0">
        {render(shown, incompleteAt)}
        {expanded && whole === null && cut && (
          <p className="mt-1 text-xs text-muted-foreground">
            The rest of this question hasn’t loaded here. See the full ask below.
          </p>
        )}
      </div>
      {more && (
        <Button
          type="button"
          variant="link"
          size="xs"
          className="h-auto px-0 text-muted-foreground hover:text-foreground max-md:min-h-11"
          aria-controls={contentId}
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? "Show less" : "Show more"}
        </Button>
      )}
    </div>
  );
}

function SeeFullAsk({
  position,
  onShowAsk,
}: {
  position: number;
  onShowAsk: (position: number) => void;
}) {
  return (
    <Button
      type="button"
      variant="link"
      size="sm"
      className="h-auto self-start px-0 text-muted-foreground hover:text-foreground max-md:min-h-11"
      onClick={() => onShowAsk(position)}
    >
      See the full ask
    </Button>
  );
}

/** The highlighted card for something the ticket needs from a person, titled by its need. */
export function TicketAttentionCard({
  title,
  testId,
  className,
  children,
}: {
  title: string;
  testId?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section
      aria-label={title}
      data-testid={testId}
      className={cn(
        "flex flex-col gap-3 rounded-lg border border-brand-accent/50 bg-brand-accent/[0.06] p-3 dark:bg-brand-accent/10",
        className,
      )}
    >
      <p className="flex items-start gap-2 text-sm font-semibold text-brand-accent">
        <HandIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
        {title}
      </p>
      {children}
    </section>
  );
}

function askerName(
  ask: TicketAsk,
  identities: IdentityPage | undefined,
  viewerId: string | null,
): string | null {
  if (ask.raised_by_user_id) return personLabel(ask.raised_by_user_id, viewerId);
  if (!ask.raised_by_session_id) return null;
  return rolesBySession(identities).get(ask.raised_by_session_id)?.name ?? "an agent";
}

const NAME_LIST = new Intl.ListFormat("en", { style: "long", type: "conjunction" });

export function FactoryTicketDecision({
  ask,
  viewerId,
  identities,
  canAnswer,
  answer,
  onReply,
  children,
  hasSignableApproval = false,
  askText = null,
  onShowAsk,
  linkedPullRequests = NO_PULL_REQUESTS,
  askedOn,
  afterQuestion,
}: {
  ask: TicketAsk;
  linkedPullRequests?: LoadedTicketPullRequests;
  viewerId: string | null;
  identities: IdentityPage | undefined;
  /** Whether the viewer may comment, which is how an answer is posted. */
  canAnswer: boolean;
  answer: UseMutationResult<unknown, Error, string>;
  /** Takes the viewer to the comment box, where a reply in their own words answers it too. */
  onReply?: () => void;
  /** Pending formal sign-off rows, composed into the ask card by the ticket heading. */
  children?: ReactNode;
  /** A pending formal approval can need this viewer even when the ask names someone else. */
  hasSignableApproval?: boolean;
  /** The whole text of the comment that raised the ask, once the timeline has loaded it. */
  askText?: string | null;
  /** Scrolls the timeline to the ask's comment and highlights it. */
  onShowAsk?: (position: number) => void;
  /** Names the sub-task an ask comes from when its parent's panel shows it. */
  askedOn?: ReactNode;
  /** A line under the question, such as a spend-limit ask's amounts. */
  afterQuestion?: ReactNode;
}) {
  // The ask a one-click answer went to; its buttons stay off until the ticket shows the next one.
  // An ask is known by where it was raised, when and what it asks; any of them may be absent.
  const askKey = `${ask.position ?? ""}|${ask.raised_at ?? ""}|${ask.question ?? ""}`;
  const [answeredAsk, setAnsweredAsk] = useState<string | null>(null);
  const answered = answeredAsk === askKey;
  const audience = askAudience(ask, viewerId);
  // Read as the viewer reads it before folding, so the fold's offsets are into the shown text.
  const question = questionForViewer((ask.question ?? "").trim(), viewerId);
  const wholeQuestion = askText === null ? null : questionForViewer(askText, viewerId);
  // Measured on the server's copy as stored, before trimming.
  const cut = storedQuestionMayBeCut(ask.question);
  const isQuestion = ask.reason === QUESTION_REASON;
  const title = hasSignableApproval ? "Your approval is needed" : askAttentionText(ask, viewerId);
  const position = typeof ask.position === "number" ? ask.position : null;
  const seeFullAsk = position !== null && onShowAsk && (
    <SeeFullAsk position={position} onShowAsk={onShowAsk} />
  );
  const needsViewer = audience.kind === "you";
  const asker = askerName(ask, identities, viewerId);
  // The people the question waits on, never its asker; the title says it when that's only you.
  const responders = (ask.responders ?? []).filter((id) => id !== ask.raised_by_user_id);
  const forWhom =
    responders.length === 0 || (responders.length === 1 && responders[0] === viewerId)
      ? null
      : NAME_LIST.format(responders.map((id) => personLabel(id, viewerId)));
  // Buttons come only from the agent's structured options, for a question this viewer
  // can answer. A sign-off ask is answered by approval, and Reply is always offered.
  const options = needsViewer && isQuestion && canAnswer ? (ask.options ?? []) : [];
  return (
    <TicketAttentionCard
      title={title}
      testId={
        needsViewer || hasSignableApproval ? "factory-ticket-decision" : "factory-ticket-waiting"
      }
    >
      {askedOn && (
        <p data-testid="factory-ticket-decision-asked-on" className="text-xs text-muted-foreground">
          {askedOn}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        {asker && `From ${asker}`}
        {forWhom && `${asker ? ", for" : "For"} ${forWhom}`}
        {typeof ask.raised_at === "number" && (
          <>
            {(asker || forWhom) && " · "}
            <SessionUpdatedLabel updatedAt={ask.raised_at} />
          </>
        )}
      </p>
      <FoldedQuestion
        key={askKey}
        stored={question}
        whole={wholeQuestion}
        cut={cut}
        render={(text, incompleteAt) =>
          text ? (
            <TicketMarkdown
              linkedPullRequests={linkedPullRequests}
              incompleteAt={incompleteAt}
              className="rounded-md border border-brand-accent/20 bg-background/60 p-3 text-[15px] font-medium"
            >
              {text}
            </TicketMarkdown>
          ) : (
            <p className="text-sm font-medium">
              {needsViewer ? "This ticket needs your response." : "This ticket needs a response."}
            </p>
          )
        }
      />
      {afterQuestion}
      {!isQuestion && (
        <p className="text-sm text-muted-foreground">Required approval: {ask.reason}</p>
      )}
      {needsViewer && !canAnswer && (
        <p className="text-sm text-muted-foreground">
          Answering needs Editor access to this project.
        </p>
      )}
      {canAnswer && options.length > 0 && (
        <div className="flex flex-col gap-1.5" data-testid="factory-ticket-decision-options">
          {options.map((option) => (
            <Button
              key={option}
              type="button"
              size="sm"
              variant="outline"
              className="h-auto min-h-8 w-full justify-start gap-2 py-1.5 text-left whitespace-normal"
              disabled={answer.isPending || answered}
              // The choice is posted as offered, so the answered card quotes exactly it.
              onClick={() =>
                answer.mutate(option, {
                  onSuccess: () => setAnsweredAsk(askKey),
                })
              }
            >
              {option}
            </Button>
          ))}
        </div>
      )}
      {needsViewer && canAnswer && isQuestion && onReply && !answered && (
        <div className="flex items-center gap-2">
          {/* A phone's 44px touch floor, drawn rather than a hit area so it can't overlap Show more. */}
          <Button
            type="button"
            variant="default"
            size="sm"
            className="max-md:min-h-11"
            onClick={onReply}
          >
            Reply
          </Button>
        </div>
      )}
      {children}
      {seeFullAsk}
      {answered && (
        <p role="status" className="text-sm text-muted-foreground">
          Answer posted.
        </p>
      )}
      {answer.isError && (
        <p role="alert" className="text-sm text-destructive">
          {writeErrorMessage(answer.error)}
        </p>
      )}
    </TicketAttentionCard>
  );
}
