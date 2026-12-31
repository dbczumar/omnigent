// What a new agent's chat knows before its session snapshot loads: the harness it was launched
// on, and the agent whose thread it is. The header badge, orb and Tasks panel read these from
// send until the session's own snapshot and chat list catch up.

import { useSyncExternalStore } from "react";

interface LaunchedSession {
  harness?: string;
  agentId?: string;
}

const launchedSessions = new Map<string, LaunchedSession>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function record(sessionId: string, fields: LaunchedSession): void {
  launchedSessions.set(sessionId, { ...launchedSessions.get(sessionId), ...fields });
  for (const listener of listeners) listener();
}

export function recordLaunchedHarness(sessionId: string, harness: string): void {
  record(sessionId, { harness });
}

export function recordLaunchedAgent(sessionId: string, agentId: string): void {
  record(sessionId, { agentId });
}

export function launchedHarness(sessionId: string | null | undefined): string | undefined {
  return sessionId ? launchedSessions.get(sessionId)?.harness : undefined;
}

export function launchedAgentId(sessionId: string | null | undefined): string | undefined {
  return sessionId ? launchedSessions.get(sessionId)?.agentId : undefined;
}

export function useLaunchedHarness(sessionId: string | null | undefined): string | undefined {
  return useSyncExternalStore(subscribe, () => launchedHarness(sessionId));
}

export function useLaunchedAgentId(sessionId: string | null | undefined): string | undefined {
  return useSyncExternalStore(subscribe, () => launchedAgentId(sessionId));
}
