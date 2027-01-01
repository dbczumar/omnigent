// A first visit goes to the built-in agent's thread, or its composer, and no further.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { authenticatedFetch } from "@/lib/identity";
import { firstVisitDestination, type LoadOmniLanding } from "./firstVisit";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const OMNI_THREAD: LoadOmniLanding = async () => ({ projectName: "Omni", threadId: "thread 1" });
const OMNI_NO_THREAD: LoadOmniLanding = async () => ({ projectName: "Omni", threadId: null });
const NO_OMNI: LoadOmniLanding = async () => null;

function sessionsResponse(data: unknown[], ok = true): Response {
  return new Response(JSON.stringify({ data }), {
    status: ok ? 200 : 500,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  vi.mocked(authenticatedFetch).mockReset();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("firstVisitDestination", () => {
  it("is not a first visit once the person has a session of their own", async () => {
    vi.mocked(authenticatedFetch).mockResolvedValue(sessionsResponse([{ id: "s1" }]));
    await expect(firstVisitDestination(OMNI_THREAD)).resolves.toBeNull();
  });

  it("goes to the built-in agent's thread when there is one", async () => {
    vi.mocked(authenticatedFetch).mockResolvedValue(sessionsResponse([]));
    await expect(firstVisitDestination(OMNI_THREAD)).resolves.toBe("/c/thread%201");
  });

  it("files into the agent's project when there is no thread yet", async () => {
    vi.mocked(authenticatedFetch).mockResolvedValue(sessionsResponse([]));
    await expect(firstVisitDestination(OMNI_NO_THREAD)).resolves.toBe("/?project=Omni");
  });

  it("stays on the plain home page when no built-in agent is available", async () => {
    vi.mocked(authenticatedFetch).mockResolvedValue(sessionsResponse([]));
    await expect(firstVisitDestination(NO_OMNI)).resolves.toBeNull();
  });

  it("does nothing when the sessions check fails", async () => {
    vi.mocked(authenticatedFetch).mockResolvedValue(sessionsResponse([], false));
    const load = vi.fn(OMNI_THREAD);
    await expect(firstVisitDestination(load)).resolves.toBeNull();
    expect(load).not.toHaveBeenCalled();
  });
});
