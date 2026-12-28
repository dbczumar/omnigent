import { useEffect, useRef } from "react";
import { useNavigate } from "@/lib/routing";
import { authenticatedFetch } from "@/lib/identity";
import { getOmniAgentThread, listOmniAgents } from "@/lib/omniAgentsApi";

/**
 * Where a person's first visit lands: their Omni thread when they have one, else
 * the composer filed into Omni's project. `null` when this isn't a first visit,
 * meaning they already have a session of their own.
 */
export async function firstVisitDestination(): Promise<string | null> {
  const sessions = await authenticatedFetch("/v1/sessions?limit=1&visibility=mine");
  if (!sessions.ok) return null;
  const { data } = (await sessions.json()) as { data?: unknown[] };
  if ((data?.length ?? 0) > 0) return null;
  const omni = (await listOmniAgents()).find((agent) => agent.builtin === "omni");
  if (!omni) return null;
  const { conversation_id: thread } = await getOmniAgentThread(omni.id);
  if (thread) return `/c/${encodeURIComponent(thread)}`;
  return `/?${new URLSearchParams({ project: omni.name })}`;
}

// Checked once per page load: after that, the bare home page is the plain composer.
let firstVisitChecked = false;

/** Sends a first visit to the bare home page (`bareHome`) on to Omni. */
export function useFirstVisitRedirect(bareHome: boolean): void {
  const navigate = useNavigate();
  // Read when the check resolves, so a person who has already moved on stays put.
  // Not an effect cleanup: StrictMode's replayed effect would cancel the only check.
  const stillBareHome = useRef(bareHome);
  stillBareHome.current = bareHome;
  useEffect(() => {
    if (!bareHome || firstVisitChecked) return;
    firstVisitChecked = true;
    void firstVisitDestination()
      .catch(() => null)
      .then((destination) => {
        if (destination && stillBareHome.current) navigate(destination, { replace: true });
      });
  }, [bareHome, navigate]);
}

/** For tests: forget that this page load already checked. */
export function resetFirstVisitCheckForTests(): void {
  firstVisitChecked = false;
}
