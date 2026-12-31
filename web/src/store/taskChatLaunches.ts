// A task's new chat opens before its runner starts, so the click isn't held for the host.
// Until the launch lands the chat has no host, and a message sent then waits here.

import { useChatStore } from "@/store/chatStore";

const launching = new Set<string>();

/** Whether *conversationId*'s runner is still being started by this browser. */
export function isTaskChatLaunching(conversationId: string | null | undefined): boolean {
  return conversationId != null && launching.has(conversationId);
}

/**
 * Start *conversationId*'s runner with *launch*, holding the messages sent to it until the
 * runner is bound. A failed launch keeps them held, so nothing is sent to a chat with no host.
 *
 * :returns: The launch, settled.
 */
export async function launchTaskChat(
  conversationId: string,
  launch: () => Promise<unknown>,
): Promise<void> {
  launching.add(conversationId);
  try {
    await launch();
  } catch {
    return;
  } finally {
    launching.delete(conversationId);
  }
  const store = useChatStore.getState();
  store.markRunnerLaunched(conversationId);
  store.releaseHostHeldMessages(conversationId);
  store.maybeFlushQueuedHead(conversationId);
}

export function resetTaskChatLaunchesForTesting(): void {
  launching.clear();
}
