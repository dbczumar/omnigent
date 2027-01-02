import { ChevronRightIcon } from "lucide-react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";

const RAW_SHELL_SYNTAX_RE = /(?:^|\s)(?:for\s+\w+\s+in\b|while\s+|rm\s+-|&&|\|\||;\s*do\b|\$\()/;
const HOST_PATH_RE =
  /(?:^|[\s"'`(])(\/(?:home|Users|tmp|var|private|ephemeral|opt|etc|usr|root|workspace)(?:\/[^\s"'`),;]+)*)/g;
const OPAQUE_FILENAME_RE =
  /\b(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{12,}|[a-z0-9_-]{16,})\.(?:json|tmp|log|cache|bak|txt)\b/gi;

/** Strip host paths and opaque generated filenames from a shell description. */
export function sanitizeOmniShellText(raw: string): string {
  const cleaned = raw
    .replace(HOST_PATH_RE, (match, pathPart: string) =>
      match.slice(0, match.length - pathPart.length),
    )
    .replace(OPAQUE_FILENAME_RE, "")
    .replace(/\s+([.,;:!?])/g, "$1")
    .replace(/\s{2,}/g, " ")
    .replace(/(?:\s+(?:in|from|at|under|of|for))+\s*([.,;:!?]?)$/i, "$1")
    .trim();
  return cleaned;
}

/** Plain-language summary of a shell command for non-engineer Omni Agent chats. */
export function describeOmniShellAction(command: string, description?: string | null): string {
  if (description && !RAW_SHELL_SYNTAX_RE.test(description)) {
    const cleaned = sanitizeOmniShellText(description);
    if (cleaned.length >= 6) {
      return cleaned;
    }
  }

  const normalized = command.trim();
  const isDelete = /\b(?:rm|unlink|rmdir)\b/.test(normalized);
  if (isDelete) {
    if (/\b(?:cache|tmp|temp|scratch)\b|\.cache\b|\/tmp\b/i.test(normalized)) {
      return "Remove temporary or cache files";
    }
    return "Remove files";
  }
  if (/\bgit\s+push\b/.test(normalized)) {
    return "Push changes to Git";
  }
  if (/\bgit\b/.test(normalized)) {
    return "Run a Git operation";
  }
  if (/\b(?:curl|wget)\b/.test(normalized)) {
    return "Make a network request";
  }
  if (/\b(?:mv|cp)\b/.test(normalized)) {
    return "Move or copy files";
  }
  return "Run a system command";
}

interface OmniShellApprovalSummaryProps {
  command: string;
  description?: string | null;
  cwd?: string | null;
  sandboxDisabled?: boolean;
  commandTruncated?: boolean;
  pending: boolean;
}

/**
 * Plain-language shell approval body for normal Omni Agent chats.
 * Keeps raw shell loops, host working directories, and opaque filenames
 * tucked behind an opt-in disclosure while preserving full inspection on tap.
 */
export function OmniShellApprovalSummary({
  command,
  description,
  cwd,
  sandboxDisabled = false,
  commandTruncated = false,
  pending,
}: OmniShellApprovalSummaryProps) {
  const summary = describeOmniShellAction(command, description);

  return (
    <div className="flex flex-col gap-1.5 text-sm">
      <span className="text-foreground" data-testid="omni-shell-approval-summary">
        {pending ? `The agent wants to: ${summary}.` : summary}
      </span>
      {sandboxDisabled && (
        <span data-testid="approval-card-sandbox-disabled" className="font-medium text-destructive">
          Runs outside the sandbox.
        </span>
      )}
      {pending && (
        <Collapsible className="flex flex-col gap-1.5">
          <CollapsibleTrigger
            type="button"
            data-testid="omni-shell-approval-details-toggle"
            className="mobile-touch-target inline-flex min-h-[44px] w-fit items-center gap-1 text-xs text-muted-foreground hover:text-foreground md:min-h-7 [&[data-state=open]>svg]:rotate-90"
          >
            <ChevronRightIcon className="size-3.5 transition-transform" />
            Show command details
          </CollapsibleTrigger>
          <CollapsibleContent className="flex flex-col gap-1.5">
            {command && (
              <pre
                data-testid="approval-card-command"
                className="max-h-64 overflow-y-auto rounded bg-muted px-2 py-1 font-mono text-xs text-foreground whitespace-pre-wrap break-all"
              >
                {command}
              </pre>
            )}
            {commandTruncated && (
              <span
                data-testid="approval-card-command-truncated"
                className="text-xs text-muted-foreground"
              >
                Command truncated in preview — only the beginning is shown.
              </span>
            )}
            {cwd && (
              <span className="text-xs" data-testid="approval-card-cwd">
                <span className="text-muted-foreground">Working directory: </span>
                <code className="rounded bg-muted px-1 py-0.5 font-mono break-all">{cwd}</code>
              </span>
            )}
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  );
}
