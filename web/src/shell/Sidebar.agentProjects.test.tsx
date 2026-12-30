// An Omni Agent's backing project stays out of the Projects section, even with no display name.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { TooltipProvider } from "@/components/ui/tooltip";
import { SidebarDataProvider } from "@/hooks/useSidebarData";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { sidebarConfig } from "@/lib/sidebarConfig";
import { writeSidebarOwnerFilter } from "@/lib/sessionFilterPreferences";
import { sessionRowsPage } from "@/lib/sidebarData";
import { Sidebar } from "@/shell/Sidebar";
import { conversation } from "@/test/sidebarMockHelpers";
import { showWholeSidebarForTests } from "@/test/sidebarNavDefaults";

vi.mock("@/components/PermissionsModal", () => ({ PermissionsModal: () => null }));

const AGENT_PROJECT_ID = "f5d2322d85bf4c0e9a1b7e3d6c2a8f01";
const PLAIN_PROJECT = { id: "proj_alpha", name: "Alpha", icon: null, muted: false };
const AGENT_PROJECT = {
  id: AGENT_PROJECT_ID,
  name: "",
  icon: null,
  muted: false,
  factory_enabled: false,
  omni_agent_id: AGENT_PROJECT_ID,
};

function renderSidebarWithSharedAgent(
  shared: unknown[],
  {
    projects = [PLAIN_PROJECT, AGENT_PROJECT],
    sessions = [] as ReturnType<typeof conversation>[],
  } = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const { pathname } = new URL(String(input), "http://localhost");
      if (pathname === "/v1/me") return Response.json({ user_id: "alice" });
      if (pathname === "/v1/sessions/projects") return Response.json(projects);
      if (pathname === "/v1/factory/shared-projects")
        return Response.json({ object: "list", data: shared, next_cursor: null });
      if (pathname === "/v1/projects/order")
        return Response.json({ sort_mode: "name", ordered_project_ids: [] });
      if (pathname === "/v1/sessions") return Response.json(sessionRowsPage(sessions));
      return Response.json({ object: "list", data: [], next_cursor: null });
    }),
  );
  return render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider
        info={{ ...FALLBACK_SERVER_INFO, factory_available: true, features: {} }}
      >
        <SidebarDataProvider config={{ ...sidebarConfig, sharedAvailable: true }}>
          <TooltipProvider>
            <MemoryRouter>
              <Sidebar open onClose={() => {}} />
            </MemoryRouter>
          </TooltipProvider>
        </SidebarDataProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  showWholeSidebarForTests();
  writeSidebarOwnerFilter("all");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  showWholeSidebarForTests();
});

it("does not list an agent's backing project under Projects when it has no display name", async () => {
  renderSidebarWithSharedAgent([]);

  // A plain project shows the Projects header, so the absence below is not an empty section.
  expect(await screen.findByText("Alpha")).toBeInTheDocument();
  expect(screen.queryByText(AGENT_PROJECT_ID)).toBeNull();
});

// A shared agent's name falls back to its id, and the shared list carries only its id and owner.
it("does not list a shared agent's backing project under Projects when it has no display name", async () => {
  renderSidebarWithSharedAgent([
    {
      id: AGENT_PROJECT_ID,
      name: AGENT_PROJECT_ID,
      owner_id: "bob",
      omni_agent_id: AGENT_PROJECT_ID,
    },
  ]);

  expect(await screen.findByText("Alpha")).toBeInTheDocument();
  expect(screen.queryByText(AGENT_PROJECT_ID)).toBeNull();
});

// A session filed with an agent's id as its project name made a plain project named
// after that id; it has no name of its own to list.
it("does not list a project named with a bare id under Projects, and keeps its sessions", async () => {
  const stray = {
    id: "9d800b59aa0c4e1b8f3d2c6e7a5b4d10",
    name: AGENT_PROJECT_ID,
    icon: null,
    muted: false,
  };
  renderSidebarWithSharedAgent([], {
    projects: [PLAIN_PROJECT, AGENT_PROJECT, stray],
    sessions: [conversation("conv_stray", { title: "Filed in the stray", project_id: stray.id })],
  });

  expect(await screen.findByText("Alpha")).toBeInTheDocument();
  expect(await screen.findByText("Filed in the stray")).toBeInTheDocument();
  expect(screen.queryByText(AGENT_PROJECT_ID)).toBeNull();
});
