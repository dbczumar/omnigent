// The harness a new agent's chat was launched on, kept from send until the session's
// own snapshot loads, so its header badge doesn't start on the generic glyph.

import { useSyncExternalStore } from "react";

const launchedHarnesses = new Map<string, string>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function recordLaunchedHarness(sessionId: string, harness: string): void {
  launchedHarnesses.set(sessionId, harness);
  for (const listener of listeners) listener();
}

export function launchedHarness(sessionId: string | null | undefined): string | undefined {
  return sessionId ? launchedHarnesses.get(sessionId) : undefined;
}

export function useLaunchedHarness(sessionId: string | null | undefined): string | undefined {
  return useSyncExternalStore(subscribe, () => launchedHarness(sessionId));
}
