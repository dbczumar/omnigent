// Plain-language approval view for recurring background watches (`sys_watch_set`).
// Renders source, interval, duration, and scope by default (both visually and in the
// accessibility tree), and mounts raw commands, JSON parameters, and internal flags
// only after the user explicitly expands technical details.

import { ChevronRightIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import type { WatchApprovalReviewData } from "@/lib/watchApprovalReview";

interface WatchApprovalReviewProps {
  review: WatchApprovalReviewData;
  rawPreview?: string;
  pending: boolean;
}

export function WatchApprovalReview({
  review,
  rawPreview = "",
  pending,
}: WatchApprovalReviewProps) {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!pending) setOpen(false);
  }, [pending]);

  const hasTechnicalDetails = Boolean(review.command || review.technicalFlags || rawPreview);

  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="watch-approval-review">
      <p className="text-foreground" data-testid="watch-approval-lead">
        {pending
          ? `The agent wants to run a recurring check: ${review.source}.`
          : `${review.source} (${review.interval.toLowerCase()}, ${review.duration.toLowerCase()}).`}
      </p>
      {review.capNotice && pending && (
        <p className="text-xs text-muted-foreground" data-testid="watch-approval-cap-notice">
          {review.capNotice}
        </p>
      )}
      {pending && (
        <dl
          className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 rounded-md bg-muted/50 px-2.5 py-2 text-sm"
          data-testid="watch-approval-summary"
          aria-label="Recurring check summary"
        >
          <dt className="text-muted-foreground">Source</dt>
          <dd className="min-w-0 font-medium text-foreground">{review.source}</dd>
          <dt className="text-muted-foreground">Interval</dt>
          <dd className="min-w-0 text-foreground">{review.interval}</dd>
          <dt className="text-muted-foreground">Duration</dt>
          <dd className="min-w-0 text-foreground">{review.duration}</dd>
          <dt className="text-muted-foreground">Scope</dt>
          <dd className="min-w-0 text-foreground">{review.scope}</dd>
        </dl>
      )}
      {pending && hasTechnicalDetails && (
        <Collapsible open={open} onOpenChange={setOpen} className="flex flex-col gap-1.5">
          <CollapsibleTrigger
            type="button"
            data-testid="watch-approval-details-toggle"
            className="mobile-touch-target inline-flex min-h-[44px] w-fit cursor-pointer items-center gap-1 text-xs text-muted-foreground hover:text-foreground md:min-h-7 [&[data-state=open]>svg]:rotate-90"
          >
            <ChevronRightIcon className="size-3.5 transition-transform" />
            {open ? "Hide technical details" : "Show technical details"}
          </CollapsibleTrigger>
          <CollapsibleContent className="flex flex-col gap-1.5">
            {open ? (
              <>
                {review.technicalFlags && (
                  <p
                    className="font-mono text-xs text-muted-foreground"
                    data-testid="watch-approval-technical-flags"
                  >
                    {review.technicalFlags}
                  </p>
                )}
                {review.command && (
                  <pre
                    data-testid="watch-approval-command"
                    className="max-h-64 overflow-y-auto rounded bg-muted px-2 py-1 font-mono text-xs text-foreground whitespace-pre-wrap break-all"
                  >
                    {review.command}
                  </pre>
                )}
                {rawPreview && (
                  <pre
                    data-testid="watch-approval-raw-preview"
                    className="max-h-64 overflow-y-auto rounded bg-muted px-2 py-1 font-mono text-xs text-foreground whitespace-pre-wrap break-words"
                  >
                    {rawPreview}
                  </pre>
                )}
              </>
            ) : null}
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  );
}
