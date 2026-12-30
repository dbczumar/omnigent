import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HeaderLandingMenu } from "./HeaderHarnessMenu";
import type { HeaderHarnessEntry } from "./MobileHeaderControlsSlot";

function entry(overrides: Partial<HeaderHarnessEntry> = {}): HeaderHarnessEntry {
  return {
    sessionId: null,
    label: "Claude Code · Opus 5.5",
    icon: null,
    open: vi.fn(),
    ...overrides,
  };
}

function openMenu() {
  fireEvent.pointerDown(screen.getByRole("button", { name: "Agent actions" }), { button: 0 });
}

describe("HeaderLandingMenu", () => {
  afterEach(cleanup);

  it("names the harness and opens its menu once ⋯ has closed, returning focus to ⋯", async () => {
    const offered = entry();
    render(<HeaderLandingMenu harnessEntry={offered} />);
    openMenu();
    const item = screen.getByTestId("header-harness-entry");
    expect(item).toHaveTextContent("Claude Code · Opus 5.5");
    fireEvent.click(item);
    await waitFor(() => expect(offered.open).toHaveBeenCalledOnce());
    expect(offered.open).toHaveBeenCalledWith(
      screen.getByRole("button", { name: "Agent actions" }),
    );
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("shows a harness it can't switch, without opening it", () => {
    const offered = entry({ label: "Claude Code", disabled: true });
    render(<HeaderLandingMenu harnessEntry={offered} />);
    openMenu();
    const item = screen.getByTestId("header-harness-entry");
    expect(item).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(item);
    expect(offered.open).not.toHaveBeenCalled();
  });
});
