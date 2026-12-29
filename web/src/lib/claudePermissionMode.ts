// Claude Code's permission modes. Two vocabularies: every mode
// `--permission-mode` accepts when starting a session, and the subset a
// running session can be switched to (see the SWITCHABLE list below).

import { nativeCodingAgentForHarness, WRAPPER_LABEL_KEY } from "@/lib/nativeCodingAgents";

const CLAUDE_NATIVE_PERMISSION_MODE_LABEL_KEY = "omnigent.claude_native.permission_mode";
const CLAUDE_NATIVE_WRAPPER = nativeCodingAgentForHarness("claude-native")?.wrapperLabel;

/** Whether a session runs the claude-native wrapper. Fails closed. */
export function isClaudeNativeSession(
  session: { labels?: Record<string, string | null> | null } | null | undefined,
): boolean {
  const wrapper = session?.labels?.[WRAPPER_LABEL_KEY];
  // Both sides must be set: an undefined registry lookup must not match a
  // session with no wrapper label.
  return !!wrapper && wrapper === CLAUDE_NATIVE_WRAPPER;
}

export interface ClaudePermissionModeOption {
  value: string;
  label: string;
  description: string;
}

export const CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE = "default";

// Claude Code's `claude --permission-mode` choices (v2.1). Keep in sync
// with `claude --help`. The prompting mode is spelled `default` on the
// wire and labelled "Manual" in Claude's own UI, which this mirrors.
export const CLAUDE_NATIVE_PERMISSION_MODES: ClaudePermissionModeOption[] = [
  {
    value: "default",
    label: "Manual",
    description: "Prompts before edits and commands",
  },
  {
    value: "auto",
    label: "Auto",
    description: "Auto-runs; a classifier blocks risky actions",
  },
  {
    value: "acceptEdits",
    label: "Accept edits",
    description: "Auto-applies file edits; commands still prompt",
  },
  {
    value: "plan",
    label: "Plan",
    description: "Plans only; makes no edits",
  },
  {
    value: "dontAsk",
    label: "Don't ask",
    description: "Auto-denies anything not pre-approved",
  },
  {
    value: "bypassPermissions",
    label: "Bypass permissions",
    description: "Runs everything; no prompts or safety checks",
  },
];

/** Modes a running session can be switched to (shift+tab-reachable). */
export const CLAUDE_NATIVE_SWITCHABLE_PERMISSION_MODES: ClaudePermissionModeOption[] =
  CLAUDE_NATIVE_PERMISSION_MODES.filter((mode) =>
    ["default", "acceptEdits", "plan", "auto"].includes(mode.value),
  );

export function isSwitchableClaudePermissionMode(mode: string | null | undefined): boolean {
  return CLAUDE_NATIVE_SWITCHABLE_PERMISSION_MODES.some((m) => m.value === mode);
}

/** Human label for a mode value, falling back to the raw value. */
export function claudePermissionModeLabel(mode: string | null | undefined): string {
  if (!mode) return "";
  return CLAUDE_NATIVE_PERMISSION_MODES.find((m) => m.value === mode)?.label ?? mode;
}

/**
 * The permission mode a running claude-native session is in, or `null` when
 * it cannot be determined.
 *
 * Prefers the label the server stamps after a confirmed switch, then the
 * launch flag. Returns `null` rather than assuming Claude's default: a
 * `permissions.defaultMode` in a settings file boots the session into a mode
 * that never appears in `terminal_launch_args`, so guessing "Manual" would
 * display a mode the session isn't in. Callers hide the picker on `null`.
 */
export function claudePermissionModeFromSession(
  session:
    | {
        labels?: Record<string, string | null> | null;
        terminalLaunchArgs?: string[] | null;
      }
    | null
    | undefined,
): string | null {
  const labelled = session?.labels?.[CLAUDE_NATIVE_PERMISSION_MODE_LABEL_KEY];
  if (labelled === "unknown") return null;
  if (typeof labelled === "string" && labelled) return labelled;
  const args = session?.terminalLaunchArgs ?? [];
  const flagIndex = args.indexOf("--permission-mode");
  if (flagIndex >= 0 && flagIndex + 1 < args.length) return args[flagIndex + 1];
  return null;
}

/** Shown while Claude Code runs a chat that asked for Auto in Manual. */
export const CLAUDE_AUTO_UNAVAILABLE_NOTICE =
  "Claude Code didn't start Auto in this chat, so it asks before edits and commands. " +
  "Auto isn't offered on every model; Sonnet and Opus have it.";

/**
 * Whether Claude Code refused the Auto a chat launched with, as it does on a model
 * without Auto. The stored launch mode stays Auto, so a relaunch on another model
 * asks for it again.
 */
export function claudeAutoUnavailable(
  session: { terminalLaunchArgs?: string[] | null } | null | undefined,
  runningMode: string,
): boolean {
  if (runningMode !== CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE) return false;
  const args = session?.terminalLaunchArgs ?? [];
  let launched: string | null = null;
  // Options end at `--`; the last selector wins, as in Claude Code's parser.
  for (let i = 0; i < args.length && args[i] !== "--"; i++) {
    if (args[i] === "--permission-mode") launched = args[i + 1] ?? null;
    else if (args[i]!.startsWith("--permission-mode=")) launched = args[i]!.slice(18);
  }
  return launched === "auto";
}
