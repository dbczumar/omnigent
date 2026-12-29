import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const stick = { isAtBottom: false, scrollToBottom: vi.fn() };

// jsdom has no layout, so the library can never report "not at the bottom";
// stand in its context to drive the button's two states.
vi.mock("use-stick-to-bottom", () => ({
  StickToBottom: () => null,
  useStickToBottomContext: () => stick,
}));

import { ConversationScrollButton } from "./conversation";

describe("ConversationScrollButton", () => {
  beforeEach(() => {
    stick.isAtBottom = false;
    stick.scrollToBottom.mockClear();
  });

  it("is hidden at the bottom", () => {
    stick.isAtBottom = true;
    render(<ConversationScrollButton docked />);
    expect(screen.queryByTestId("conversation-scroll-button")).toBeNull();
    expect(screen.queryByTestId("conversation-scroll-dock")).toBeNull();
  });

  it("floats centred when not docked", () => {
    render(<ConversationScrollButton />);
    const button = screen.getByRole("button", { name: "Jump to latest" });
    expect(button.className).toContain("left-[50%]");
    expect(screen.queryByTestId("conversation-scroll-dock")).toBeNull();
  });

  it("docks at the right of an opaque band on the composer edge", () => {
    render(<ConversationScrollButton docked />);
    const dock = screen.getByTestId("conversation-scroll-dock");
    const button = screen.getByRole("button", { name: "Jump to latest" });
    expect(dock).toContainElement(button);
    expect(dock.className).toContain("justify-end");
    expect(dock.className).toContain("from-background");
    expect(dock.className).toContain("bottom-[var(--session-composer-height,0px)]");
    expect(button.className).not.toContain("left-[50%]");
    button.click();
    expect(stick.scrollToBottom).toHaveBeenCalledWith("instant");
  });
});
