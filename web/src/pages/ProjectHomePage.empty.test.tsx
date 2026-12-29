// The real page and board together, for a project with no sessions.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { ProjectHomePage } from "./ProjectHomePage";

const mocks = vi.hoisted(() => ({ isMobile: false }));
vi.mock(import("@/hooks/useIsMobileViewport"), async (importOriginal) => ({
  ...(await importOriginal()),
  useIsMobileViewport: () => mocks.isMobile,
}));
vi.mock("@/shell/Sidebar", () => ({
  ConversationMenuItems: () => null,
  useProjectFolderMenu: vi.fn(),
}));
vi.mock("@/shell/NewChatDialog", () => ({ NewChatLandingScreen: () => null }));

function LocationProbe() {
  const { pathname, search } = useLocation();
  return <output data-testid="location">{`${pathname}${search}`}</output>;
}

function renderEmptyProject(isMobile: boolean) {
  mocks.isMobile = isMobile;
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  client.setQueryData(["projects"], [{ id: "project", name: "Payments" }]);
  client.setQueryData(["project-sessions", "Payments", "updated_at", false], {
    pages: [{ data: [], has_more: false }],
    pageParams: [undefined],
  });
  client.setQueryData(["hosts", { includeSandbox: true }], []);
  render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
        <MemoryRouter initialEntries={["/projects/Payments"]}>
          <TooltipProvider>
            <Routes>
              <Route path="/projects/:projectName" element={<ProjectHomePage />} />
            </Routes>
            <LocationProbe />
          </TooltipProvider>
        </MemoryRouter>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

it("names an empty project on a phone and starts its first session", () => {
  renderEmptyProject(true);
  expect(screen.getByRole("heading", { level: 1, name: "Payments" })).toBeVisible();
  expect(screen.queryByRole("tab")).toBeNull();
  const empty = within(screen.getByTestId("project-empty"));
  fireEvent.click(empty.getByRole("button", { name: "New session" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/?project=Payments");
});

it("opens the composer over an empty project on desktop", () => {
  renderEmptyProject(false);
  const empty = within(screen.getByTestId("project-empty"));
  fireEvent.click(empty.getByRole("button", { name: "New session" }));
  expect(screen.getByTestId("project-floating-composer")).toBeInTheDocument();
});
