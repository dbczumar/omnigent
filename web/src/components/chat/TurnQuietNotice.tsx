// One quiet line under an agent chat's last reply when the turn would otherwise
// look stuck or finished for no reason: it ended without a reply, or it is still
// running with nothing new on screen.
import { useEffect, useRef, useState } from "react";
import { formatDuration } from "@/lib/relativeTime";
import type { RenderItem } from "@/lib/renderItems";
import { humanizeToolName } from "@/lib/toolTitle";
import type { ActiveResponse } from "@/store/types";

/** A live turn with nothing new for this long gets a line saying so. */
export const TURN_QUIET_AFTER_S = 30;
const TICK_MS = 5_000;
/**
 * How long after a turn ends in this tab its last items may still arrive. A native
 * harness reports the turn's end before its transcript forwarder posts the reply.
 */
export const LATE_REPLY_GRACE_MS = 10_000;

/** What the line says, or null for none. `quietForS` is how long nothing has changed. */
export function turnQuietNoticeText({
  items,
  live,
  lifecycle,
  quietForS,
  endedAgoMs = null,
}: {
  items: RenderItem[];
  live: boolean;
  lifecycle: ActiveResponse["state"] | undefined;
  quietForS: number;
  /** How long ago this tab saw the turn end, or null when it was loaded already ended. */
  endedAgoMs?: number | null;
}): string | null {
  if (live) {
    if (quietForS < TURN_QUIET_AFTER_S) return null;
    const last = items.at(-1);
    const elapsed = formatDuration(quietForS);
    if (last?.kind === "tool" && last.state === "input-available") {
      return `Still waiting on ${humanizeToolName(last.execution.name)} · ${elapsed}`;
    }
    return `Still running, nothing new for ${elapsed}`;
  }
  if (lifecycle !== "completed") return null;
  // A last tool call that never got a result gets the "stopped before finishing" line instead.
  const lastWork = items.findLast(
    (item) => item.kind !== "reasoning" && item.kind !== "subagent_activity",
  );
  if (lastWork?.kind === "tool" && lastWork.state === "no-output") return null;
  // A failure, a question or any text already explains how the turn ended.
  const explained = items.some(
    (item) =>
      (item.kind === "text" && item.text.trim() !== "") ||
      item.kind === "error" ||
      item.kind === "policy_denied" ||
      item.kind === "elicitation",
  );
  if (explained) return null;
  // Until its last items can have arrived, a turn isn't known to have no reply.
  if (endedAgoMs !== null && endedAgoMs < LATE_REPLY_GRACE_MS) return null;
  return "This turn ended without a reply.";
}

/** How long ago `endedAt` was, re-read until the late-reply grace has run out. */
function useEndedAgoMs(endedAt: number | null): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (endedAt === null) return undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A timer can fire a little before the wall clock reaches its mark, so check again then.
    const check = () => {
      const current = Date.now();
      setNow(current);
      const remaining = endedAt + LATE_REPLY_GRACE_MS - current;
      if (remaining > 0) timer = setTimeout(check, remaining);
    };
    check();
    return () => clearTimeout(timer);
  }, [endedAt]);
  return endedAt === null ? null : Math.max(0, now - endedAt);
}

/** True once the late-reply grace after `endedAt` has run out; `endedAt` null means it never applies. */
export function useLateReplyGraceOver(endedAt: number | null): boolean {
  const endedAgoMs = useEndedAgoMs(endedAt);
  return endedAgoMs === null || endedAgoMs >= LATE_REPLY_GRACE_MS;
}

/** How much of the last item has arrived, so text still streaming in counts as new. */
function lastItemProgress(last: RenderItem | undefined): string {
  if (last?.kind === "text" || last?.kind === "reasoning") return String(last.text.length);
  if (last?.kind === "tool") return `${last.state}:${last.output?.length ?? 0}`;
  return "";
}

/** Forwarder posts can trail a turn's start by this long, so a bubble this new is still live. */
const RECENT_TURN_WINDOW_MS = 60_000;

/** Changes whenever a turn's items grow or its last item fills in. */
export function turnItemsProgress(items: readonly RenderItem[]): string {
  const last = items.at(-1);
  return `${items.length}:${last?.itemId ?? ""}:${lastItemProgress(last)}`;
}

/**
 * Epoch ms at which this tab saw a turn settle, moved to each later arrival of its items;
 * null for a turn that was already settled when it rendered, such as one loaded from history.
 * A native harness reports the turn's end before its forwarder posts the last items, and
 * those posts can trickle in for several seconds, so the grace runs from the latest one.
 *
 * @param settled - Whether the turn reads as over now.
 * @param progress - The turn's {@link turnItemsProgress}.
 * @param createdAtS - When the turn's bubble started, in epoch seconds.
 */
export function useWatchedTurnEndAt(
  settled: boolean,
  progress: string,
  createdAtS?: number,
): number | null {
  // A turn whose first item only lands after the end mounts settled; one this recent is
  // still arriving, not history, so it gets the grace too.
  const [seen, setSeen] = useState(() => {
    const arriving =
      settled && createdAtS !== undefined && Date.now() - createdAtS * 1000 < RECENT_TURN_WINDOW_MS;
    return { settled, progress, endedAt: arriving ? Date.now() : (null as number | null) };
  });
  if (seen.settled !== settled || seen.progress !== progress) {
    const watched = settled && (!seen.settled || seen.endedAt !== null);
    setSeen({ settled, progress, endedAt: watched ? Date.now() : null });
  }
  return seen.endedAt;
}

/** Seconds since `items` last changed or the turn went live, re-read every few seconds while `live`. */
function useQuietForS(items: RenderItem[], live: boolean): number {
  const last = items.at(-1);
  // `live` is part of it so a settled turn that wakes again starts counting from now.
  const signature = `${live}:${items.length}:${last?.itemId ?? ""}:${lastItemProgress(last)}`;
  const changedAtRef = useRef({ signature, at: Date.now() });
  if (changedAtRef.current.signature !== signature) {
    changedAtRef.current = { signature, at: Date.now() };
  }
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return undefined;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, [live]);
  return Math.max(0, Math.floor((now - changedAtRef.current.at) / 1000));
}

export function TurnQuietNotice({
  items,
  live,
  lifecycle,
  endedAt = null,
}: {
  items: RenderItem[];
  live: boolean;
  lifecycle: ActiveResponse["state"] | undefined;
  /** Epoch ms at which this tab saw the turn end; null when it loaded already ended. */
  endedAt?: number | null;
}) {
  const quietForS = useQuietForS(items, live);
  const endedAgoMs = useEndedAgoMs(endedAt);
  const text = turnQuietNoticeText({ items, live, lifecycle, quietForS, endedAgoMs });
  if (text === null) return null;
  return (
    <p className="mt-1 text-sm text-muted-foreground" data-testid="turn-quiet-notice" role="status">
      {text}
    </p>
  );
}
