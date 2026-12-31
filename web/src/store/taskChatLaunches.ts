// A task's new chat opens before its runner starts, so the click isn't held for the host.
// Until the launch lands the chat has no host, and a message sent then waits here.

import { useSyncExternalStore } from "react";

import { useChatStore } from "@/store/chatStore";

const launching = new Set<string>();
const listeners = new Set<() => void>();
const refreshers = new Map<string, () => Promise<unknown>>();

const TASK_CHAT_LAUNCH_FAILED =
  "This task's chat couldn't start on its host. Reopen the task to try again.";

function notify(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Thrown by a launch whose chat lost its claim: *winner* is the task's chat instead. */
export class TaskChatReplaced extends Error {
  readonly winner: string;

  constructor(winner: string) {
    super("The task's chat is another one");
    this.winner = winner;
  }
}

/** Resolved by a launch that had no runner to start, such as for a thread with no host. */
export const NO_TASK_CHAT_RUNNER = Symbol("no task chat runner");

type LaunchOutcome = "launched" | "no_runner" | "failed" | TaskChatReplaced;

async function attempt(launch: () => Promise<unknown>): Promise<LaunchOutcome> {
  try {
    return (await launch()) === NO_TASK_CHAT_RUNNER ? "no_runner" : "launched";
  } catch (err) {
    return err instanceof TaskChatReplaced ? err : "failed";
  }
}

/** Whether *conversationId*'s runner is still being started by this browser. */
export function isTaskChatLaunching(conversationId: string | null | undefined): boolean {
  return conversationId != null && launching.has(conversationId);
}

/** {@link isTaskChatLaunching}, re-rendering when the launch settles. */
export function useTaskChatLaunching(conversationId: string | null | undefined): boolean {
  return useSyncExternalStore(subscribe, () => isTaskChatLaunching(conversationId));
}

/**
 * Re-read *conversationId*'s session with *refresh* once its launch lands, before its held
 * sends flush, so the open chat learns its host while they are still held.
 *
 * :returns: Unregisters *refresh*.
 */
export function onTaskChatLaunched(
  conversationId: string,
  refresh: () => Promise<unknown>,
): () => void {
  refreshers.set(conversationId, refresh);
  return () => {
    if (refreshers.get(conversationId) === refresh) refreshers.delete(conversationId);
  };
}

/**
 * Start *conversationId*'s runner with *launch*, holding the messages sent to it until the
 * runner is bound. A failed launch is retried once; if that fails too, the held messages
 * are failed so each waits for the user's Retry instead of a host that never comes. A launch
 * that throws {@link TaskChatReplaced} moves the held messages to the winning chat instead.
 *
 * :returns: The launch, settled.
 */
export async function launchTaskChat(
  conversationId: string,
  launch: () => Promise<unknown>,
): Promise<void> {
  if (launching.has(conversationId)) return;
  launching.add(conversationId);
  notify();
  let outcome: LaunchOutcome = "failed";
  try {
    outcome = await attempt(launch);
    // A host can refuse a launch for a moment, such as while it's still starting a runner.
    if (outcome === "failed") outcome = await attempt(launch);
    const refresh = refreshers.get(conversationId);
    if (outcome === "launched" && refresh) await refresh().catch(() => undefined);
  } finally {
    launching.delete(conversationId);
    notify();
  }
  const store = useChatStore.getState();
  if (outcome instanceof TaskChatReplaced) {
    // Sent by the winner's own drain, which waits for its host.
    store.moveHostHeldMessages(conversationId, outcome.winner);
    return;
  }
  if (outcome === "failed") {
    store.failHostHeldMessages(conversationId, TASK_CHAT_LAUNCH_FAILED);
    return;
  }
  store.releaseHostHeldMessages(conversationId);
  // Only a runner just bound is known to be up; the chat's drain checks any other host.
  if (outcome !== "launched") return;
  store.markRunnerLaunched(conversationId);
  store.maybeFlushQueuedHead(conversationId);
}

export function resetTaskChatLaunchesForTesting(): void {
  launching.clear();
  refreshers.clear();
  notify();
}
