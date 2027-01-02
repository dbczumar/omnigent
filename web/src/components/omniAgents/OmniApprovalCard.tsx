// How an approval card reads in a normal Omni Agent chat, where the person answering is not the
// agent's developer. The core ApprovalCard asks `useOmniApproval` what to change and renders the
// registered Omni body in place of its developer view.

import type { BashCommandSubject } from "@/lib/approvalSubject";
import type { ShellActionCategory } from "@/lib/shellActionCategory";
import type { RememberScope } from "@/lib/types";
import { useOmniChatStrictAllowlist } from "./omniChatViewContext";
import { OmniShellApprovalSummary } from "./OmniShellApprovalSummary";

/** What an approval card knows about its request when it picks an Omni body. */
export interface OmniApprovalRequest {
  /** The request already has its own plain-language review, such as a recurring check's. */
  hasOwnReview: boolean;
  shellCommand: BashCommandSubject | null;
  codexCommand?: { command: string; cwd: string | null; reason: string | null } | null;
  cwd?: string | null;
  actionCategory?: ShellActionCategory | null;
}

/** A shell command, summarized as the kind of action it takes. */
interface OmniShellApproval {
  kind: "shell";
  command: string;
  actionCategory: ShellActionCategory | null;
  description: string | null;
  cwd: string | null;
  sandboxDisabled: boolean;
  commandTruncated: boolean;
}

export type OmniApprovalView = OmniShellApproval;

/** Picks the Omni body for a request, or null when the entry does not apply to it. */
type OmniApprovalSelector = (request: OmniApprovalRequest) => OmniApprovalView | null;

function selectShellApproval(request: OmniApprovalRequest): OmniShellApproval | null {
  const { codexCommand, shellCommand, actionCategory = null } = request;
  if (codexCommand) {
    return {
      kind: "shell",
      command: codexCommand.command,
      actionCategory,
      description: codexCommand.reason,
      cwd: codexCommand.cwd,
      sandboxDisabled: false,
      commandTruncated: false,
    };
  }
  if (!shellCommand) return null;
  return {
    kind: "shell",
    command: shellCommand.command,
    actionCategory,
    description: shellCommand.fields.find((field) => field.name === "description")?.value ?? null,
    cwd: request.cwd ?? null,
    sandboxDisabled: shellCommand.sandboxDisabled,
    commandTruncated: shellCommand.commandTruncated,
  };
}

// Checked in order; the first entry that applies supplies the body.
const OMNI_APPROVAL_SELECTORS: readonly OmniApprovalSelector[] = [selectShellApproval];

export interface OmniApproval {
  /**
   * Whether the card may offer grants that outlive this request (session or always allows,
   * remembered command prefixes, a switch to auto mode). A normal Omni chat offers none of them.
   */
  offersStandingGrants: boolean;
  /** The "don't ask again" scope the card may offer, given the one the request advertised. */
  rememberScope: RememberScope | null;
  /** The Omni body to render instead of the developer view, when one applies. */
  view: OmniApprovalView | null;
  /** The pending card's title when `view` is set. */
  pendingTitle: string;
}

/** How the approval card should read for the current chat. */
export function useOmniApproval(
  request: OmniApprovalRequest,
  rememberScope: RememberScope | null | undefined,
): OmniApproval {
  const strict = useOmniChatStrictAllowlist();
  return omniApprovalFor(strict, request, rememberScope);
}

export function omniApprovalFor(
  strict: boolean,
  request: OmniApprovalRequest,
  rememberScope: RememberScope | null | undefined,
): OmniApproval {
  let view: OmniApprovalView | null = null;
  if (strict && !request.hasOwnReview) {
    for (const select of OMNI_APPROVAL_SELECTORS) {
      view = select(request);
      if (view) break;
    }
  }
  return {
    offersStandingGrants: !strict,
    // A tool-wide grant (every Bash call) is too broad here; a host-scoped one stays.
    rememberScope: strict && rememberScope && !rememberScope.host ? null : (rememberScope ?? null),
    view,
    pendingTitle: "Approve action",
  };
}

/** The Omni body for an approval card; a responded card keeps only the summary. */
export function OmniApprovalCardBody({
  view,
  pending,
}: {
  view: OmniApprovalView;
  pending: boolean;
}) {
  switch (view.kind) {
    case "shell":
      return pending ? (
        <OmniShellApprovalSummary
          command={view.command}
          actionCategory={view.actionCategory}
          description={view.description}
          cwd={view.cwd}
          sandboxDisabled={view.sandboxDisabled}
          commandTruncated={view.commandTruncated}
          pending
        />
      ) : (
        <OmniShellApprovalSummary
          command={view.command}
          actionCategory={view.actionCategory}
          description={view.description}
          pending={false}
        />
      );
  }
}
