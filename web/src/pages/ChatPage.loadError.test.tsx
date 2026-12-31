import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/sessionsApi";
import { retryConversationLoad } from "@/store/chatStore";
import type * as ChatStoreModule from "@/store/chatStore";
import { ConversationLoadError } from "./ChatPage";

vi.mock("@/store/chatStore", async (importOriginal) => ({
  ...(await importOriginal<typeof ChatStoreModule>()),
  retryConversationLoad: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderError(error: Error) {
  render(
    <MemoryRouter>
      <ConversationLoadError conversationId="conv_1" error={error} />
    </MemoryRouter>,
  );
}

describe("ConversationLoadError", () => {
  it("says a missing chat wasn't found, without its id, the error or a retry", () => {
    renderError(new ApiError("Conversation not found", 404, "not_found"));

    expect(screen.getByRole("heading", { name: "Chat not found" })).toBeInTheDocument();
    expect(screen.getByText("There's no chat at this link.")).toBeInTheDocument();
    expect(screen.queryByText(/conv_1/)).toBeNull();
    expect(screen.queryByText(/Conversation not found/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByRole("link", { name: "Start a new chat" })).toHaveAttribute("href", "/");
  });

  it.each([
    ["a server error", new ApiError("server restarting", 503, null)],
    ["a dropped connection", new TypeError("Failed to fetch")],
  ])("offers to load the session again after %s", (_case, error) => {
    renderError(error);

    expect(
      screen.getByRole("heading", { name: "Couldn't load this conversation" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retryConversationLoad).toHaveBeenCalledWith("conv_1");
  });
});
