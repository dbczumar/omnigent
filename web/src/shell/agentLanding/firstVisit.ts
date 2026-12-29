import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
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

// One check per page load, shared by every mount of the home page: the page can remount
// while the check is in flight, and the mount that started it may not be the one showing.
let firstVisitCheck: Promise<string | null> | null = null;
// Set once a mounted home page has acted on the answer; after that, the bare home page is
// the plain composer.
let firstVisitHandled = false;

/**
 * Set in this browser's storage to mark the first visit as already done, so the bare
 * home page stays the plain composer even for a person with no sessions yet.
 */
export const FIRST_VISIT_DONE_STORAGE_KEY = "omnigent:first-visit-done";

function firstVisitAlreadyDone(): boolean {
  try {
    return window.localStorage.getItem(FIRST_VISIT_DONE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/** Sends a first visit to the bare home page (`bareHome`) on to Omni. */
export function useFirstVisitRedirect(bareHome: boolean): void {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  // The person moved on while still on this page (opened a chat, picked a project): an
  // answer they didn't wait for would be stale when they come back to the bare home page.
  useEffect(() => {
    if (!bareHome && firstVisitCheck) firstVisitHandled = true;
  }, [bareHome]);
  useEffect(() => {
    if (!bareHome || firstVisitHandled) return;
    if (firstVisitAlreadyDone()) {
      firstVisitHandled = true;
      return;
    }
    firstVisitCheck ??= firstVisitDestination()
      .then(async (destination) => {
        // Listing agents can create Omni's project, which a project list cached
        // earlier lacks; the composer needs it to show Omni's greeting.
        if (destination) await queryClient.invalidateQueries({ queryKey: ["projects"] });
        return destination;
      })
      .catch(() => null);
    // Cleared when this mount leaves the bare home page or unmounts, so a person who
    // has moved on stays put; a remount subscribes again.
    let showing = true;
    void firstVisitCheck.then((destination) => {
      if (!showing || firstVisitHandled) return;
      firstVisitHandled = true;
      if (destination) navigate(destination, { replace: true });
    });
    return () => {
      showing = false;
    };
  }, [bareHome, navigate, queryClient]);
}

/** For tests: forget that this page load already checked. */
export function resetFirstVisitCheckForTests(): void {
  firstVisitCheck = null;
  firstVisitHandled = false;
}
