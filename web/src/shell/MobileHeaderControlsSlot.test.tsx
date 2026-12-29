import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import {
  HeaderTitlePortal,
  HeaderTitleSlot,
  MobileHeaderControlsProvider,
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
        <HeaderTitleSlot />
      </header>
      <main>
        <HeaderTitlePortal>
          <span>Trip agent</span>
        </HeaderTitlePortal>
      </main>
    </MobileHeaderControlsProvider>,
  );
}

describe("HeaderTitlePortal", () => {
  it("names the page in the phone header", () => {
    renderHeaderAndPage();
    expect(screen.getByTestId("header-title-slot")).toHaveTextContent("Trip agent");
  });

  // An agent's landing has no chat header yet, so the page names it on desktop too.
  it("names the page in the desktop header", () => {
    isMobile.value = false;
    renderHeaderAndPage();
    expect(screen.getByTestId("header-title-slot")).toHaveTextContent("Trip agent");
  });
});
