/**
 * A new agent's session, started while its person is still typing on the New agent page,
 * so the CLI is already up when the first message goes out instead of starting after it.
 *
 * One warm start per page. It's discarded if the page is left or nothing is sent within
 * {@link WARM_START_MAX_AGE_MS}; the server keeps it if a message got in first.
 */
import { useCallback, useEffect, useMemo, useRef } from "react";
import { backgroundSessionTitlesRequestHeaders } from "@/lib/backgroundSessionTitlesPreferences";
import { authenticatedFetch } from "@/lib/identity";
import {
  OMNI_AGENT_THREAD_LABEL,
  createOmniAgent,
  discardWarmOmniAgent,
} from "@/lib/omniAgentsApi";
import { setSessionHost } from "@/lib/sessionHost";
import { CLIENT_CREATE_TOKEN_LABEL, newTempConversation } from "@/lib/tempConversationId";
import { timezoneRequestHeaders } from "@/lib/timezones";

/** A warm start nobody sent to by now is discarded; the server sweeps one left at 6 min. */
export const WARM_START_MAX_AGE_MS = 5 * 60_000;
/** Settings changed this often on one page start cold instead of warming again. */
const WARM_STARTS_PER_PAGE = 3;

/** What the new agent's session launches with; a send with different settings starts cold. */
export interface WarmLaunch {
  hostId: string;
  /** The CLI wrapper agent the session runs, not the new Omni Agent. */
  agentId: string;
  labels: Record<string, string>;
  harness?: string;
  /** The native harness the new agent is saved on, so its settings and later chats keep it. */
  workerHarness?: string;
  terminalLaunchArgs?: string[];
  model?: string;
  effort?: string;
  /** The person chose the model or effort, so the agent keeps them for later chats. */
  modelChosen?: boolean;
  costControl?: string;
  chosenName?: string;
  icon?: string;
}

/** The started agent and its session, once its send claims them. */
export interface WarmStart {
  agentId: string;
  sessionId: string;
}

interface Pending {
  key: string;
  startedAt: number;
  started: Promise<WarmStart | null>;
  /** Known once the agent is made, so a page unloading mid-create still discards it. */
  agentId: string | null;
}

function launchKey(launch: WarmLaunch): string {
  return JSON.stringify(
    Object.fromEntries(Object.entries(launch).sort(([a], [b]) => a.localeCompare(b))),
  );
}

async function startWarm(launch: WarmLaunch, onAgent: (agentId: string) => void) {
  const agent = await createOmniAgent({
    ...(launch.chosenName ? { chosen_name: launch.chosenName } : {}),
    ...(launch.icon ? { icon: launch.icon } : {}),
    ...(launch.workerHarness
      ? { worker_harness: launch.workerHarness, chat_agent_id: launch.agentId }
      : {}),
    ...(launch.modelChosen && launch.model ? { model: launch.model } : {}),
    ...(launch.modelChosen && launch.effort ? { effort: launch.effort } : {}),
    warm: true,
  });
  onAgent(agent.id);
  const response = await authenticatedFetch("/v1/sessions", {
    method: "POST",
    // A 429 never reached the server, so the shared helper may resend it.
    retryRateLimited: true,
    headers: {
      "Content-Type": "application/json",
      ...backgroundSessionTitlesRequestHeaders(),
      ...timezoneRequestHeaders(),
    },
    // The server fills the agent's own folder as the workspace; the thread label makes
    // this the person's chat with the agent, as a first send's session is.
    body: JSON.stringify({
      project_id: agent.id,
      agent_id: launch.agentId,
      host_id: launch.hostId,
      labels: {
        ...launch.labels,
        [OMNI_AGENT_THREAD_LABEL]: agent.id,
        [CLIENT_CREATE_TOKEN_LABEL]: newTempConversation().token,
      },
      terminal_launch_args: launch.terminalLaunchArgs,
      model_override: launch.model,
      reasoning_effort: launch.effort,
      cost_control_mode_override: launch.costControl,
      harness_override: launch.harness,
    }),
  });
  if (!response.ok) throw new Error(`warm start: ${response.status}`);
  const created = (await response.json()) as { id: string };
  setSessionHost(created.id, launch.hostId);
  return { agentId: agent.id, sessionId: created.id };
}

export function useWarmNewAgent() {
  const pendingRef = useRef<Pending | null>(null);
  const startsRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const discard = useCallback((options: { keepalive?: boolean } = {}) => {
    const pending = pendingRef.current;
    pendingRef.current = null;
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    timerRef.current = null;
    if (pending === null) return;
    const drop = (agentId: string) =>
      void discardWarmOmniAgent(agentId, options).catch(() => {
        /* the server sweeps one left behind */
      });
    // Discarding under a session create still in flight would strand that session, so
    // wait for it, unless the page is unloading and can't.
    if (options.keepalive && pending.agentId !== null) drop(pending.agentId);
    else void pending.started.then((started) => started && drop(started.agentId));
  }, []);

  /** Start the session for *launch* unless this page already has one for it. */
  const warm = useCallback(
    (launch: WarmLaunch) => {
      const key = launchKey(launch);
      if (pendingRef.current?.key === key) return;
      if (startsRef.current >= WARM_STARTS_PER_PAGE) return;
      discard();
      startsRef.current += 1;
      const pending: Pending = {
        key,
        startedAt: Date.now(),
        started: Promise.resolve(null),
        agentId: null,
      };
      pending.started = startWarm(launch, (agentId) => {
        pending.agentId = agentId;
      }).catch(() => {
        // An agent made before its session failed would otherwise wait for the sweep.
        if (pending.agentId !== null) void discardWarmOmniAgent(pending.agentId).catch(() => {});
        return null;
      });
      pendingRef.current = pending;
      timerRef.current = setTimeout(() => discard(), WARM_START_MAX_AGE_MS);
    },
    [discard],
  );

  /**
   * The warm start for a send with *launch*, now the caller's to claim or discard, or
   * ``null`` to start cold: none, failed, too old, or started with other settings.
   */
  const take = useCallback(
    async (launch: WarmLaunch): Promise<WarmStart | null> => {
      const pending = pendingRef.current;
      if (pending === null) return null;
      if (
        pending.key !== launchKey(launch) ||
        Date.now() - pending.startedAt > WARM_START_MAX_AGE_MS
      ) {
        discard();
        return null;
      }
      const started = await pending.started;
      if (pendingRef.current !== pending) return null;
      pendingRef.current = null;
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      timerRef.current = null;
      // A failed start already discarded its agent.
      return started;
    },
    [discard],
  );

  useEffect(() => {
    const onPageHide = () => discard({ keepalive: true });
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      discard();
    };
  }, [discard]);

  return useMemo(() => ({ warm, take, discard }), [warm, take, discard]);
}
