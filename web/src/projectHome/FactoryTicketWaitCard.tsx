import { useId, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import type { TicketLabel } from "@/lib/factoryApi";
import { Link } from "@/lib/routing";
import { factoryTicketPath, TICKET_REFERENCE } from "@/lib/factoryTicketReferences";

const WAITING_LABEL = "waiting";

/** The server's hold on Done until the app runs a merge: "… of owner/repo@sha (#817)". */
const DEPLOY_WAIT = /^on a deployed check of [\w.-]+\/[\w.-]+@([0-9a-f]{7,40})(?: \(#(\d+)\))?$/i;

/**
 * A deploy wait as a person reads it, by the pull request the ticket lists rather than the
 * commit the server checks; a wait that doesn't name its pull request falls back to the commit.
 * Null for any other wait.
 */
export function deployWaitText(value: string): string | null {
  const match = DEPLOY_WAIT.exec(value.trim());
  if (!match) return null;
  return `Waiting for the deploy that includes ${match[2] ? `#${match[2]}` : match[1]}`;
}

/** The recorded wait label, when it contains visible text. */
export function recordedTicketWait(labels: readonly TicketLabel[]): string | null {
  const value = labels.find((label) => label.key === WAITING_LABEL)?.value;
  return value?.trim() ? value : null;
}

function RecordedWaitText({
  projectId,
  text,
  whole,
}: {
  projectId: string;
  text: string;
  whole: string;
}) {
  const parts: ReactNode[] = [];
  let start = 0;
  for (const match of whole.matchAll(TICKET_REFERENCE)) {
    const index = match.index;
    // A clipped reference stays plain text until its complete number is visible.
    if (index + match[0].length > text.length) break;
    if (index > start) parts.push(text.slice(start, index));
    const reference = match[0];
    parts.push(
      <Link
        key={`${index}:${reference}`}
        to={factoryTicketPath(projectId, reference)}
        className="font-medium underline decoration-border underline-offset-2 hover:decoration-foreground"
      >
        {reference}
      </Link>,
    );
    start = index + reference.length;
  }
  if (start < text.length) parts.push(text.slice(start));
  return <span className="whitespace-pre-wrap wrap-anywhere">{parts}</span>;
}

/** A ticket's recorded wait, without inferring whether its named dependencies are still live. */
export function FactoryTicketWaitCard({
  projectId,
  labels,
}: {
  projectId: string;
  labels: readonly TicketLabel[];
}) {
  const [expandedWait, setExpandedWait] = useState<string | null>(null);
  const contentId = useId();
  const wait = recordedTicketWait(labels)?.trim();
  if (!wait) return null;
  const deploy = deployWaitText(wait);
  if (deploy) {
    return (
      <section
        aria-label="Recorded wait"
        data-testid="factory-ticket-recorded-wait"
        className="flex min-w-0 flex-col items-start gap-1 text-sm text-muted-foreground"
      >
        <p>{deploy}</p>
      </section>
    );
  }
  const firstLine = wait.split(/\r?\n/)[0]!;
  const preview =
    firstLine.length <= 120
      ? firstLine
      : (firstLine.match(/^.{120}\S{0,40}(?=\s|$)/)?.[0] ?? firstLine.slice(0, 120));
  const more = preview !== wait;
  const expanded = expandedWait === wait;
  return (
    <section
      aria-label="Recorded wait"
      data-testid="factory-ticket-recorded-wait"
      className="flex min-w-0 flex-col items-start gap-1 text-sm text-muted-foreground"
    >
      <p id={contentId}>
        Waiting:{" "}
        <RecordedWaitText projectId={projectId} text={expanded ? wait : preview} whole={wait} />
        {more && !expanded && "…"}
      </p>
      {more && (
        <Button
          type="button"
          variant="link"
          size="xs"
          className="h-auto px-0 text-muted-foreground hover:text-foreground"
          aria-controls={contentId}
          aria-expanded={expanded}
          onClick={() => setExpandedWait(expanded ? null : wait)}
        >
          {expanded ? "Show less" : "Show more"}
        </Button>
      )}
    </section>
  );
}
