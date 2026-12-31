import {
  AlarmClockIcon,
  AlertCircleIcon,
  BanIcon,
  BellIcon,
  CheckCircle2Icon,
  ChevronRightIcon,
  InfoIcon,
  RepeatIcon,
  TerminalIcon,
  type LucideIcon,
} from "lucide-react";
import { type ReactNode, useState } from "react";
import { formatMessageTimestamp } from "@/lib/relativeTime";
import type { ParsedSystemMessage, SystemMessageKind } from "@/lib/systemMessage";
import { cn } from "@/lib/utils";

const KIND_ICON: Record<
  Exclude<SystemMessageKind, "subagent_wake" | "session_resumed">,
  LucideIcon
> = {
  task_completed: CheckCircle2Icon,
  task_failed: AlertCircleIcon,
  task_cancelled: BanIcon,
  timer_fired: BellIcon,
  terminal_idle: TerminalIcon,
  interrupted: BanIcon,
  reminder: AlarmClockIcon,
  watch_notice: AlertCircleIcon,
  host_note: InfoIcon,
  generic: InfoIcon,
};

/** A reminder row's label: title if the reminder carried one, plus the local fire time. */
function reminderLabel(message: ParsedSystemMessage): string {
  const parts = ["Reminder"];
  if (message.reminderTitle) parts.push(message.reminderTitle);
  if (message.reminderAt !== undefined && Number.isFinite(message.reminderAt)) {
    parts.push(formatMessageTimestamp(message.reminderAt));
  }
  return parts.join(" · ");
}

interface SystemMessageViewProps {
  message: ParsedSystemMessage;
}

/**
 * Centered, muted marker for runtime-injected `[System: ...]` user-role
 * messages (task completion, timer firings, terminal-idle events) and fired
 * reminders. The body — tool output, error+traceback, timer note, or the
 * reminder message — is collapsed by default and reveals on click.
 *
 * Sub-agent auto-wake notices are model-facing control traffic. They remain
 * in history so the parent agent drains its inbox, but the web UI hides them
 * because the Agents rail already owns that status.
 */
export function SystemMessageView({ message }: SystemMessageViewProps) {
  if (message.kind === "subagent_wake" || message.kind === "session_resumed") return null;
  const Icon = KIND_ICON[message.kind];
  // A fired reminder reads as one of the user's own reminders, not a runtime
  // system event, so its row drops the "System:" prefix and carries the
  // reminder's title and local fire time instead. A host note is a quiet status
  // line of its own, so it drops the prefix too.
  const label = message.kind === "reminder" ? reminderLabel(message) : message.label;
  const bareLabel = message.kind === "reminder" || message.kind === "host_note";
  const labelContent = bareLabel ? (
    label
  ) : (
    <>
      <strong className="font-semibold">System:</strong> {label}
    </>
  );

  return (
    <SystemRow
      icon={Icon}
      label={labelContent}
      body={message.body}
      testId="system-message"
      kind={message.kind}
    />
  );
}

/**
 * The line an agent's automation run shows in place of the prompt it sent: the person
 * never typed it, so it doesn't sit in their bubble. The prompt opens beneath it.
 *
 * :param name: The automation's name, or ``null`` when the run didn't say.
 * :param prompt: What the run asked, shown when the line is opened.
 * :param createdAtS: When the run sent it, in epoch seconds.
 */
export function AutomationRunLine({
  name,
  prompt,
  createdAtS,
}: {
  name: string | null;
  prompt: string;
  createdAtS?: number;
}) {
  const time =
    createdAtS !== undefined && Number.isFinite(createdAtS)
      ? formatMessageTimestamp(createdAtS)
      : undefined;
  return (
    <SystemRow
      icon={RepeatIcon}
      label={name ? `Automation run · ${name}` : "Automation run"}
      trailing={time}
      body={prompt}
      testId="automation-run-line"
      truncateLabel
    />
  );
}

/** A centered, muted row whose body, if any, opens beneath it on click. */
function SystemRow({
  icon: Icon,
  label,
  body,
  testId,
  kind,
  truncateLabel = false,
  trailing,
}: {
  icon: LucideIcon;
  label: ReactNode;
  body: string;
  testId: string;
  kind?: SystemMessageKind;
  /** Keep the label on one line; its full text shows on hover. Only for a string label. */
  truncateLabel?: boolean;
  /** Text after the label that a clipped label never cuts, such as its time. */
  trailing?: string;
}) {
  const [open, setOpen] = useState(false);
  const hasBody = body.trim().length > 0;
  const fullLabel =
    typeof label === "string" ? [label, trailing].filter(Boolean).join(" · ") : undefined;
  // No flex gap between the label and its trailing text, so a clipped label keeps that room.
  const labelText = (
    <span className="flex min-w-0 items-center">
      {truncateLabel ? (
        <span className="min-w-0 truncate" title={fullLabel}>
          {label}
        </span>
      ) : (
        <span>{label}</span>
      )}
      {trailing && <span className="shrink-0 whitespace-pre">{` · ${trailing}`}</span>}
    </span>
  );
  return (
    <div
      className="my-1 flex flex-col items-center gap-1 text-muted-foreground text-sm"
      data-testid={testId}
      data-system-kind={kind}
    >
      {hasBody ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className={cn(
            // On touch screens an invisible 44px-tall layer gives the toggle a full-size hit area
            // without spacing the rows apart.
            "relative flex items-center gap-1.5 rounded py-0.5 hover:text-foreground pointer-coarse:after:absolute pointer-coarse:after:inset-x-0 pointer-coarse:after:top-1/2 pointer-coarse:after:h-11 pointer-coarse:after:-translate-y-1/2 pointer-coarse:after:content-['']",
            truncateLabel ? "min-w-0 max-w-full px-0" : "px-1.5",
          )}
          aria-expanded={open}
        >
          <Icon className="size-3.5 shrink-0" />
          {labelText}
          <ChevronRightIcon
            className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")}
          />
        </button>
      ) : (
        <div
          className={cn(
            "flex items-center gap-1.5 py-0.5",
            truncateLabel ? "min-w-0 max-w-full px-0" : "px-1.5",
          )}
        >
          <Icon className="size-3.5 shrink-0" />
          {labelText}
        </div>
      )}
      {hasBody && open && (
        <div className="relative mt-0.5 max-h-64 max-w-full overflow-auto whitespace-pre-wrap rounded-md bg-muted px-3 py-2 text-left text-sm text-muted-foreground">
          {body}
        </div>
      )}
    </div>
  );
}
