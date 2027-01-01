import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SidebarTasksLink } from "./SidebarTasksLink";

const serverInfoState = vi.hoisted(() => ({
  value: { factory_available: true } as { factory_available?: boolean } | "loading",
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => serverInfoState.value,
}));

const needsYouState = vi.hoisted(() => ({ count: 0 }));
vi.mock("@/hooks/useNeedsYouCount", () => ({
  useNeedsYouCount: (enabled: boolean) => (enabled ? needsYouState.count : 0),
}));

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location-probe">{location.pathname}</div>;
}

function renderLink(
  props: {
    active?: boolean;
    onNavigate?: () => void;
    fallback?: React.ReactNode;
  } = {},
) {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route
          path="*"
          element={
            <>
              <SidebarTasksLink
                active={props.active ?? false}
                onNavigate={props.onNavigate}
                fallback={props.fallback}
              />
              <LocationProbe />
            </>
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

describe("SidebarTasksLink", () => {
  beforeEach(() => {
    serverInfoState.value = { factory_available: true };
    needsYouState.count = 0;
  });

  afterEach(() => {
    cleanup();
  });

  it("renders fallback when factory_available is false", () => {
    serverInfoState.value = { factory_available: false };
    renderLink({ fallback: <div data-testid="legacy-inbox">Inbox</div> });
    expect(screen.queryByTestId("sidebar-tasks-link")).toBeNull();
    expect(screen.getByTestId("legacy-inbox")).toBeInTheDocument();
  });

  it("renders Tasks link to /inbox with 44px phone touch target and no badge at zero", () => {
    renderLink();
    const link = screen.getByTestId("sidebar-tasks-link");
    expect(link).toHaveAttribute("href", "/inbox");
    expect(link.textContent).toContain("Tasks");
    expect(link.className).toContain("mobile-touch-target");
    expect(link.className).toContain("sidebar-row");
    expect(screen.queryByTestId("sidebar-tasks-badge")).toBeNull();
  });

  it("displays live Needs you count badge and caps at 99+", () => {
    needsYouState.count = 4;
    const { unmount } = renderLink();
    expect(screen.getByTestId("sidebar-tasks-badge").textContent).toBe("4");
    unmount();

    needsYouState.count = 128;
    renderLink();
    expect(screen.getByTestId("sidebar-tasks-badge").textContent).toBe("99+");
  });

  it("navigates to /inbox and invokes onNavigate on click", () => {
    const onNavigate = vi.fn();
    renderLink({ onNavigate });
    fireEvent.click(screen.getByTestId("sidebar-tasks-link"));
    expect(screen.getByTestId("location-probe").textContent).toBe("/inbox");
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });
});
