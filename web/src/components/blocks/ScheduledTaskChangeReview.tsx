// An automation change's review on its approval card. A pending update shows what it changes
// in the task as stored now; anything else shows a concise sanitized preview with full text on demand.

import { useQuery } from "@tanstack/react-query";
import { ChevronRightIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { useOmniChatStrictAllowlist } from "@/components/omniAgents/omniChatViewContext";
import { taskMachineLabel } from "@/components/scheduled/taskMachineLabel";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { useHosts } from "@/hooks/useHosts";
import { retryRunStats, scheduledTaskKey } from "@/hooks/useScheduledTasks";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { sandboxOptionLabel } from "@/lib/capabilities";
import { isRetryableRequestError } from "@/lib/queryRetry";
import { parseSavedWorkflowRun } from "@/lib/savedWorkflowRun";
import { describeSchedule } from "@/lib/scheduleText";
import {
  compareScheduledTaskSettings,
  type ScheduledTaskPlacement,
  type ScheduledTaskReview,
} from "@/lib/scheduledTaskReview";
import { getScheduledTask } from "@/lib/scheduledTasksApi";
import { TextLineDiff } from "@/projectHome/TextLineDiff";
import { ElicitationMessage } from "./ElicitationMessage";

const INSTRUCTIONS_BOX = "rounded bg-muted px-2 py-1";
const INSTRUCTIONS_TEXT = "font-mono text-sm text-foreground whitespace-pre-wrap break-words";

const PREVIEW_MAX_LINES = 3;
const PREVIEW_MAX_CHARS = 220;
const FALLBACK_INSTRUCTIONS_PREVIEW = "Automated task instructions (expand to view details).";

const INTERNAL_TOOL_PATTERN =
  /\b(?:sys_[a-z0-9_]+|mcp__[a-z0-9_]+|_omnigent_factory__[a-z0-9_]+)\b/i;
const HEX_32_PATTERN = /\b[0-9a-f]{32}\b/i;
const UUID_PATTERN = /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/i;
const PLACEHOLDER_TASK_PATTERN =
  /(?:<task[_ -]?id>|\{\{?\s*task[_ -]?id\s*\}?\}|\[task[_ -]?id\]|\$\{task[_ -]?id\}|\b(?:TODO|PLACEHOLDER)_TASK_ID\b|\bT-(?:XX+|000+|TBD|PLACEHOLDER)\b)/i;
const ROUTING_KV_PATTERN =
  /\b(?:project_id|session_id|conversation_id|routing_id|target_session_id|thread_id|host_id|workflow_id)\s*[:=]\s*["'`]?[^\s,;"'`)]+["'`]?/i;
const RAW_SCHEDULE_SYNTAX_PATTERN =
  /\b(?:rrule|cron)\s*=|\bFREQ=|;\s*(?:INTERVAL|BYMINUTE|BYHOUR|BYDAY|BYMONTH|BYMONTHDAY|COUNT|UNTIL)=/i;

function lineHasInternalPlumbing(line: string): boolean {
  return (
    INTERNAL_TOOL_PATTERN.test(line) ||
    HEX_32_PATTERN.test(line) ||
    UUID_PATTERN.test(line) ||
    PLACEHOLDER_TASK_PATTERN.test(line) ||
    ROUTING_KV_PATTERN.test(line) ||
    RAW_SCHEDULE_SYNTAX_PATTERN.test(line)
  );
}

/** Remove internal tool names, placeholder task refs, and 32-char routing IDs from instructions. */
export function sanitizeScheduledInstructions(text: string): string {
  const cleanLines: string[] = [];
  for (const rawLine of text.split(/\r?\n/)) {
    if (lineHasInternalPlumbing(rawLine)) continue;
    if (
      rawLine.trim() === "" &&
      (cleanLines.length === 0 || cleanLines[cleanLines.length - 1] === "")
    ) {
      continue;
    }
    cleanLines.push(rawLine);
  }
  while (cleanLines.length > 0 && cleanLines[cleanLines.length - 1] === "") {
    cleanLines.pop();
  }
  return cleanLines.join("\n").trim();
}

/** Short, screen-reader-safe preview for the collapsed instructions box (<= 3 lines, <= 220 chars). */
export function summarizeScheduledInstructions(
  text: string,
  options: { hideInternals?: boolean } = {},
): string {
  const { hideInternals = true } = options;
  const source = hideInternals ? sanitizeScheduledInstructions(text) : text.trim();
  if (!source) return FALLBACK_INSTRUCTIONS_PREVIEW;
  const nonEmptyLines = source
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  const slicedLines = nonEmptyLines.slice(0, PREVIEW_MAX_LINES);
  let preview = slicedLines.join("\n");
  const truncatedByLines = nonEmptyLines.length > PREVIEW_MAX_LINES;
  if (preview.length > PREVIEW_MAX_CHARS) {
    const cut = preview.slice(0, PREVIEW_MAX_CHARS);
    const lastSpace = cut.lastIndexOf(" ");
    preview = `${(lastSpace > PREVIEW_MAX_CHARS * 0.6 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
  } else if (truncatedByLines) {
    preview = `${preview}…`;
  }
  return preview;
}

/** Strip internal routing IDs and raw recurrence syntax (rrule/FREQ/cron) from summary lines. */
export function sanitizeScheduledSummary(summary: string): string {
  const rawLines = summary.split(/\r?\n/);
  const lowerSummaryWithoutSettings = rawLines
    .filter((line) => !line.startsWith("Settings: "))
    .join("\n")
    .toLowerCase();

  const lines: string[] = [];
  for (const line of rawLines) {
    if (line.startsWith("Settings: ")) {
      const rawEntries = line.slice("Settings: ".length).split(", ");
      const tzEntry = rawEntries.find((entry) => entry.startsWith("timezone="));
      const timezone = tzEntry ? tzEntry.slice("timezone=".length).trim() : undefined;

      const entries: string[] = [];
      for (const entry of rawEntries) {
        if (HEX_32_PATTERN.test(entry) || UUID_PATTERN.test(entry)) continue;
        if (/^rrule=/i.test(entry)) {
          const rawRule = entry.slice("rrule=".length).trim();
          const described = describeSchedule(rawRule, timezone).trim();
          if (
            described &&
            !RAW_SCHEDULE_SYNTAX_PATTERN.test(described) &&
            !lowerSummaryWithoutSettings.includes(described.toLowerCase())
          ) {
            entries.push(`Schedule: ${described}`);
          }
          continue;
        }
        if (/^cron=/i.test(entry) || RAW_SCHEDULE_SYNTAX_PATTERN.test(entry)) continue;
        entries.push(entry);
      }
      if (entries.length > 0) {
        lines.push(`Settings: ${entries.join(", ")}`);
      }
      continue;
    }
    const cleaned = line
      .replace(/\b(?:rrule|cron)\s*=\s*[^\s,)]+/gi, "")
      .replace(/\bFREQ=[A-Z0-9;=,.\-…]+/gi, "")
      .replace(/\b[0-9a-f]{32}\b/gi, "")
      .replace(/\s{2,}/g, " ")
      .trimEnd();
    lines.push(cleaned);
  }
  return lines.join("\n");
}

export function ScheduledTaskChangeReview({
  review,
  pending,
}: {
  review: ScheduledTaskReview;
  pending: boolean;
}) {
  // Kept here so the full text stays open when the stored task arrives and the view changes.
  const [showFull, setShowFull] = useState(false);
  const hideInternals = useOmniChatStrictAllowlist();

  // Collapse expanded instructions once the approval is answered (Approved / Rejected).
  useEffect(() => {
    if (!pending) setShowFull(false);
  }, [pending]);

  // Once answered, the stored task may already hold the new text, so only a pending update compares.
  const taskId = pending && review.storedAsIs ? review.taskId : null;
  const previewText = summarizeScheduledInstructions(review.instructions, { hideInternals });
  const expandedText = hideInternals
    ? sanitizeScheduledInstructions(review.instructions) || FALLBACK_INSTRUCTIONS_PREVIEW
    : review.instructions;
  const instructions = {
    previewText,
    expandedText,
    open: showFull,
    onOpenChange: setShowFull,
  };
  const displaySummary = hideInternals ? sanitizeScheduledSummary(review.summary) : review.summary;
  return (
    <>
      <ElicitationMessage message={displaySummary} className="whitespace-pre-line" />
      {taskId === null ? (
        <Instructions {...instructions} folded />
      ) : (
        <StoredTaskChanges review={review} taskId={taskId} instructions={instructions} />
      )}
    </>
  );
}

interface InstructionsProps {
  previewText: string;
  expandedText: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/** The update's changes to the task as the server has it now; folded instructions until then. */
function StoredTaskChanges({
  review,
  taskId,
  instructions,
}: {
  review: ScheduledTaskReview;
  taskId: string;
  instructions: InstructionsProps;
}) {
  const task = useQuery({
    queryKey: scheduledTaskKey(taskId),
    queryFn: () => getScheduledTask(taskId),
    staleTime: 0,
    // The shared rule can't see that a task error for a missing or hidden task is final.
    retry: (failures, error) => isRetryableRequestError(error) && retryRunStats(failures, error),
  });
  // A copy cached before this card may predate an earlier change, so compare a fresh read only.
  const current = task.isFetchedAfterMount && task.status === "success" ? task.data : null;
  const compared = current && compareScheduledTaskSettings(review.summary, current);
  const machine = compared?.machine;
  // Host names only for a move to or from a pinned host; the chat page usually has the list.
  const { data: hosts } = useHosts({
    enabled:
      machine != null &&
      [machine.from, machine.to].some(
        ({ executionTarget, hostId }) => executionTarget === "connected_host" && hostId !== null,
      ),
  });
  const info = useServerInfo();
  if (current === null || compared === null) {
    return (
      <>
        {task.isError && (
          <p className="text-sm text-muted-foreground">
            Couldn&apos;t load this automation, so its changes can&apos;t be shown.
          </p>
        )}
        <Instructions {...instructions} folded />
      </>
    );
  }
  const { unchanged } = compared;
  const sandboxLabel = sandboxOptionLabel(info !== "loading" ? info.sandbox_provider : null);
  const machineLabel = (placement: ScheduledTaskPlacement) =>
    taskMachineLabel({ ...placement, viewerRole: current.viewerRole }, hosts, sandboxLabel);
  const changed = machine
    ? [
        ...compared.changed,
        { label: "Machine", from: machineLabel(machine.from), to: machineLabel(machine.to) },
      ]
    : compared.changed;
  const sameText = current.prompt === review.instructions;
  // A new agent may start a saved workflow another way, so the server can rewrite its run.
  const rewritable =
    sameText && parseSavedWorkflowRun(current.prompt) !== null && !unchanged.includes("Agent");
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="scheduled-task-changes">
      {(changed.length > 0 || unchanged.length > 0) && (
        <ul className="flex flex-col gap-0.5">
          {changed.map(({ label, from, to }) => (
            <li key={label}>
              {label}: <code className="font-mono">{from}</code> →{" "}
              <code className="font-mono">{to}</code>
            </li>
          ))}
          {unchanged.length > 0 && (
            <li className="text-muted-foreground">Unchanged: {unchanged.join(", ")}</li>
          )}
        </ul>
      )}
      {rewritable ? null : sameText ? (
        <p className="text-muted-foreground">The instructions are unchanged.</p>
      ) : (
        <TextLineDiff
          before={current.prompt}
          after={review.instructions}
          testId="scheduled-task-change-diff"
        />
      )}
      <Instructions {...instructions} folded={rewritable} />
    </div>
  );
}

/** The full instructions on demand, below a concise sanitized preview when *folded*. */
function Instructions({
  previewText,
  expandedText,
  open,
  onOpenChange,
  folded,
}: InstructionsProps & { folded: boolean }) {
  return (
    <Collapsible
      open={open}
      onOpenChange={onOpenChange}
      className="group flex flex-col gap-1 text-sm"
    >
      {folded && !open && (
        // Padding outside the clamp, so the cut-off fourth line can't show through it.
        <div className={INSTRUCTIONS_BOX}>
          <pre
            className={`line-clamp-3 ${INSTRUCTIONS_TEXT}`}
            data-testid="scheduled-task-instructions-start"
          >
            {previewText}
          </pre>
        </div>
      )}
      <CollapsibleTrigger className="flex w-fit cursor-pointer items-center gap-1 text-muted-foreground hover:text-foreground">
        <ChevronRightIcon className="size-3 transition-transform group-data-[state=open]:rotate-90" />
        Show full instructions
      </CollapsibleTrigger>
      <CollapsibleContent>
        {open ? (
          <pre className={`max-h-64 overflow-y-auto ${INSTRUCTIONS_BOX} ${INSTRUCTIONS_TEXT}`}>
            {expandedText}
          </pre>
        ) : null}
      </CollapsibleContent>
    </Collapsible>
  );
}
