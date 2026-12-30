// Claude previews may end mid-JSON; recover only received command text and report truncation.

import type { ElicitationRequest } from "./events";

export interface BashRequestField {
  name: string;
  /** The field's value as shown: a string as-is, anything else as JSON. */
  value: string;
}

export interface BashCommandSubject {
  /** The command text, with its line breaks decoded from the JSON string. */
  command: string;
  /** True when the preview ended before the command did. */
  commandTruncated: boolean;
  /** True when the preview ended early, so later request fields may be missing. */
  requestTruncated: boolean;
  /** The request's fields other than `command`, in order. */
  fields: BashRequestField[];
  /** True when the request turns the sandbox off for this command. */
  sandboxDisabled: boolean;
}

const BASH_CALL = /^Bash\(([\s\S]*)$/;
// The command's JSON string, up to its closing quote (group 2) or the end of a cut preview. A
// trailing lone backslash is left out, because it may be the start of an escape the cut removed.
const COMMAND_FIELD = /"command"\s*:\s*"((?:[^"\\]|\\[\s\S])*)("?)/;
const SANDBOX_OFF = /"dangerouslyDisableSandbox"\s*:\s*true/;
const SUMMARY_LIMIT = 80;

/** Decode the body of a JSON string that may be cut mid-escape; falls back to the raw text. */
function decodeJsonString(raw: string): string {
  try {
    return JSON.parse(`"${raw}"`) as string;
  } catch {
    // A cut `\uXXXX` escape: drop the incomplete tail and decode what is left.
    const complete = raw.replace(/\\u[0-9a-fA-F]{0,3}$/, "");
    try {
      return JSON.parse(`"${complete}"`) as string;
    } catch {
      return complete;
    }
  }
}

function fieldValue(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * The command and other fields of a `Bash(...)` permission preview, or null when the preview is
 * not a Bash call with a JSON input.
 */
export function bashCommandOf(contentPreview: string): BashCommandSubject | null {
  const call = BASH_CALL.exec(contentPreview.trim());
  if (!call) return null;
  let body = call[1];
  if (body.endsWith(")")) body = body.slice(0, -1);
  if (!body.startsWith("{")) return null;
  try {
    const parsed: unknown = JSON.parse(body);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const { command, ...rest } = parsed as Record<string, unknown>;
    if (typeof command !== "string") return null;
    return {
      command,
      commandTruncated: false,
      requestTruncated: false,
      fields: Object.entries(rest).map(([name, value]) => ({ name, value: fieldValue(value) })),
      sandboxDisabled: rest.dangerouslyDisableSandbox === true,
    };
  } catch {
    // Not a whole JSON object: the preview was cut. Keep what the command field holds.
  }
  const field = COMMAND_FIELD.exec(body);
  return {
    command: field ? decodeJsonString(field[1]) : "",
    commandTruncated: field === null || field[2] !== '"',
    requestTruncated: true,
    fields: [],
    sandboxDisabled: SANDBOX_OFF.test(body),
  };
}

/** The command's first non-empty line, shortened for a one-line summary; `…` marks more lines. */
function firstLine(command: string): string {
  const lines = command.split("\n").filter((part) => part.trim() !== "");
  const text = (lines[0] ?? "").trim();
  const shortened = text.length > SUMMARY_LIMIT ? `${text.slice(0, SUMMARY_LIMIT - 1)}…` : text;
  return lines.length > 1 ? `${shortened} …` : shortened;
}

/** One-line label for a collapsed row, e.g. `Bash · git push origin release`. */
export function approvalActionSummary(elicitation: ElicitationRequest): string | null {
  const shell = bashCommandOf(elicitation.contentPreview);
  if (shell === null) return null;
  const summary = firstLine(shell.command);
  return summary ? `Bash · ${summary}` : "Bash";
}

/**
 * A gating line: "<harness> wants to call|use **<tool>**". Group 2 is the tool name. Only this
 * exact shape is a tool call; authored policy prompts stay verbatim.
 */
export const TOOL_NAME_MESSAGE = /^(.+ wants to (?:call|use) )\*\*([^\s*]+)\*\*$/;

// Input fields that name what a non-shell tool call acts on, most telling first.
const SUBJECT_INPUT_FIELDS = ["file_path", "notebook_path", "path", "url", "pattern", "query"];

/**
 * What a collapsed verdict line names for a gated tool call: the Bash command verbatim, else the
 * input field that says most about the call, else the tool's name (`isToolName`). Null when the
 * message is not a tool-call gate.
 */
export function gatedCallSubject(call: {
  message: string;
  contentPreview: string;
  toolInput: Record<string, unknown> | null;
}): { text: string; isToolName: boolean } | null {
  const tool = TOOL_NAME_MESSAGE.exec(call.message)?.[2];
  if (tool === undefined) return null;
  const toolName = { text: tool, isToolName: true };
  if (tool === "Bash") {
    const command = call.toolInput?.command;
    if (typeof command === "string" && command.trim() !== "")
      return { text: command, isToolName: false };
    // The preview is cut at a fixed length, so a cut command is not shown as if it were whole.
    const shell = bashCommandOf(call.contentPreview);
    if (shell !== null && !shell.commandTruncated && shell.command.trim() !== "") {
      return { text: shell.command, isToolName: false };
    }
    return toolName;
  }
  for (const field of SUBJECT_INPUT_FIELDS) {
    const value = call.toolInput?.[field];
    if (typeof value === "string" && value.trim() !== "") return { text: value, isToolName: false };
  }
  return toolName;
}
