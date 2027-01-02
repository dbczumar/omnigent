// Plain-language parser for recurring watch (`sys_watch_set`) approval cards.
// Keeps raw shell commands, serialized JSON parameters, and internal execution
// flags out of the default collapsed view while preserving them for opt-in inspection.

import { sanitizeOmniShellText } from "@/components/omniAgents/OmniShellApprovalSummary";

const WATCH_HEADER_RE =
  /^Agent wants to attach a background watcher to this session\s*\(([^)]+)\)\.?/i;
const WATCH_CAP_RE = /^This session already runs (\d+) watchers/im;
const WATCH_NOTE_RE = /^Note:\s*(.+)$/im;
const RAW_SHELL_SYNTAX_RE = /(?:^|\s)(?:for\s+\w+\s+in\b|while\s+|rm\s+-|&&|\|\||;\s*do\b|\$\(|\|)/;
const URL_RE = /https?:\/\/([^\s"'`),;]+)/i;

export interface WatchApprovalReviewData {
  source: string;
  interval: string;
  duration: string;
  scope: string;
  capNotice: string | null;
  command: string;
  technicalFlags: string | null;
}

function formatDurationUnit(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const rounded = Math.round(seconds);
  if (rounded < 60) return `${rounded} ${rounded === 1 ? "second" : "seconds"}`;
  if (rounded % 3600 === 0) {
    const hours = rounded / 3600;
    return `${hours} ${hours === 1 ? "hour" : "hours"}`;
  }
  if (rounded % 60 === 0) {
    const minutes = rounded / 60;
    return `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  }
  if (rounded >= 3600) {
    const hours = Math.floor(rounded / 3600);
    const mins = Math.round((rounded % 3600) / 60);
    return mins > 0
      ? `${hours} ${hours === 1 ? "hour" : "hours"} ${mins} ${mins === 1 ? "minute" : "minutes"}`
      : `${hours} ${hours === 1 ? "hour" : "hours"}`;
  }
  const minutes = Math.floor(rounded / 60);
  const secs = rounded % 60;
  return `${minutes} ${minutes === 1 ? "minute" : "minutes"} ${secs} ${secs === 1 ? "second" : "seconds"}`;
}

export function formatWatchInterval(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return "Recurring interval";
  const rounded = Math.round(seconds);
  if (rounded === 60) return "Every minute";
  if (rounded === 3600) return "Every hour";
  return `Every ${formatDurationUnit(rounded)}`;
}

export function formatWatchDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return "Bounded session watch";
  return `Up to ${formatDurationUnit(seconds)}`;
}

function describeWatchSource(command: string, note: string | null): string {
  if (note && !RAW_SHELL_SYNTAX_RE.test(note)) {
    const cleaned = sanitizeOmniShellText(note);
    if (cleaned.length >= 4) return cleaned;
  }

  const urlMatch = URL_RE.exec(command);
  if (urlMatch?.[1]) {
    try {
      const parsed = new URL(`https://${urlMatch[1]}`);
      if (parsed.hostname) return `Status check for ${parsed.hostname}`;
    } catch {
      // Fall through to intent heuristics.
    }
  }

  const normalized = command.trim();
  if (/\bgh\s+(?:pr|run|workflow|issue)\b/i.test(normalized)) {
    return "GitHub status check";
  }
  if (/\bgit\b/i.test(normalized)) {
    return "Git repository status check";
  }
  if (/\b(?:curl|wget|http)\b/i.test(normalized)) {
    return "Web endpoint status check";
  }
  if (/\b(?:kubectl|docker|systemctl|ps|lsof|ss|netstat)\b/i.test(normalized)) {
    return "Service or process status check";
  }
  return "Background status check";
}

function describeWatchScope(mode: string | null, repeat: boolean | null): string {
  const trigger =
    mode === "on_change"
      ? "Notifies this chat when the status changes"
      : mode === "on_match"
        ? "Notifies this chat when the condition matches"
        : mode === "on_exit_zero"
          ? "Notifies this chat when the check succeeds"
          : mode === "on_exit_nonzero"
            ? "Notifies this chat if the check fails"
            : "Reports updates back to this chat";
  const cadence =
    repeat === true ? "repeats until stopped" : repeat === false ? "stops after first alert" : null;
  return [trigger, cadence, "runs on this host"].filter(Boolean).join(" · ");
}

interface ParsedWatchJson {
  command?: string;
  intervalSeconds?: number;
  ttlSeconds?: number;
  mode?: string;
  repeat?: boolean;
  note?: string;
}

function extractWatchJson(contentPreview: string): ParsedWatchJson | null {
  const trimmed = contentPreview.trim();
  if (!trimmed.startsWith("{")) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object") return null;
  const root = parsed as Record<string, unknown>;
  const nested =
    (root.arguments && typeof root.arguments === "object"
      ? (root.arguments as Record<string, unknown>)
      : null) ??
    (root.input && typeof root.input === "object"
      ? (root.input as Record<string, unknown>)
      : null) ??
    (root.params && typeof root.params === "object"
      ? (root.params as Record<string, unknown>)
      : null);
  const src = nested ?? root;
  const toolName = String(root.tool_name ?? root.name ?? root.tool ?? "");
  const isWatchTool = /sys_watch_set/i.test(toolName);
  const hasWatchKeys =
    typeof src.command === "string" &&
    (typeof src.interval_seconds === "number" ||
      typeof src.ttl_seconds === "number" ||
      typeof src.mode === "string");
  if (!isWatchTool && !hasWatchKeys) return null;

  return {
    command: typeof src.command === "string" ? src.command : undefined,
    intervalSeconds: typeof src.interval_seconds === "number" ? src.interval_seconds : undefined,
    ttlSeconds: typeof src.ttl_seconds === "number" ? src.ttl_seconds : undefined,
    mode: typeof src.mode === "string" ? src.mode : undefined,
    repeat: typeof src.repeat === "boolean" ? src.repeat : undefined,
    note: typeof src.note === "string" ? src.note : undefined,
  };
}

function parseNumberSeconds(raw: string | undefined): number | null {
  if (!raw) return null;
  const match = /^([0-9]+(?:\.[0-9]+)?)s?$/i.exec(raw.trim());
  if (!match?.[1]) return null;
  const value = Number.parseFloat(match[1]);
  return Number.isFinite(value) ? value : null;
}

/**
 * Parse a recurring watch (`sys_watch_set`) approval prompt into a plain-language
 * review object, or return null when the card is not a watch approval.
 */
export function parseWatchApproval(
  message: string,
  contentPreview: string,
): WatchApprovalReviewData | null {
  const headerMatch = WATCH_HEADER_RE.exec(message.trim());
  const jsonParams = extractWatchJson(contentPreview);
  if (!headerMatch && !jsonParams) return null;

  const kv = new Map<string, string>();
  const rawFlags = headerMatch?.[1]?.trim() ?? null;
  if (rawFlags) {
    for (const part of rawFlags.split(",")) {
      const idx = part.indexOf("=");
      if (idx > 0) {
        kv.set(part.slice(0, idx).trim().toLowerCase(), part.slice(idx + 1).trim());
      }
    }
  }

  const quotedLines = message
    .split(/\r?\n/)
    .filter((line) => line.startsWith("> "))
    .map((line) => line.slice(2));
  const command = (jsonParams?.command ?? quotedLines.join("\n")).trim();

  const noteMatch = WATCH_NOTE_RE.exec(message);
  const note = jsonParams?.note ?? noteMatch?.[1]?.trim() ?? null;

  const mode = jsonParams?.mode ?? kv.get("mode") ?? null;
  const intervalSeconds =
    jsonParams?.intervalSeconds ?? parseNumberSeconds(kv.get("interval")) ?? null;
  const ttlSeconds = jsonParams?.ttlSeconds ?? parseNumberSeconds(kv.get("ttl")) ?? null;
  const repeatRaw = kv.get("repeat")?.toLowerCase();
  const repeat =
    jsonParams?.repeat ?? (repeatRaw === "true" ? true : repeatRaw === "false" ? false : null);

  const capMatch = WATCH_CAP_RE.exec(message);
  const capNotice = capMatch?.[1]
    ? `This session already runs ${capMatch[1]} active watchers.`
    : null;

  const technicalFlags =
    rawFlags ??
    ([
      mode ? `mode=${mode}` : null,
      intervalSeconds !== null ? `interval=${intervalSeconds}s` : null,
      ttlSeconds !== null ? `ttl=${ttlSeconds}s` : null,
      repeat !== null ? `repeat=${repeat}` : null,
    ]
      .filter(Boolean)
      .join(", ") ||
      null);

  return {
    source: describeWatchSource(command, note),
    interval: formatWatchInterval(intervalSeconds),
    duration: formatWatchDuration(ttlSeconds),
    scope: describeWatchScope(mode, repeat),
    capNotice,
    command,
    technicalFlags,
  };
}
