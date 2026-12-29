import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import {
  MobileHeaderControlsProvider,
  MobileHeaderTitlePortal,
  MobileHeaderTitleSlot,
} from "./MobileHeaderControlsSlot";

const isMobile = vi.hoisted(() => ({ value: true }));
vi.mock("@/hooks/useIsMobileViewport", () => ({ useIsMobileViewport: () => isMobile.value }));

afterEach(() => {
  cleanup();
  isMobile.value = true;
});

function renderHeaderAndPage() {
  render(
    <MobileHeaderControlsProvider>
      <header>
        <MobileHeaderTitleSlot />
      </header>
      <main>
        <MobileHeaderTitlePortal>
          <span>Trip agent</span>
        </MobileHeaderTitlePortal>
      </main>
    </MobileHeaderControlsProvider>,
  );
}

describe("MobileHeaderTitlePortal", () => {
  it("names the page in the phone header", () => {
    renderHeaderAndPage();
    expect(screen.getByTestId("mobile-header-title-slot")).toHaveTextContent("Trip agent");
  });

  it("renders nothing on desktop", () => {
    isMobile.value = false;
    renderHeaderAndPage();
    expect(screen.queryByText("Trip agent")).toBeNull();
  });
});
