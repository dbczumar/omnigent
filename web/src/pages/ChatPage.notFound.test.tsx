// A chat link the server answers 404 for: the real store load, the page and its tab title.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reactRouterRouting, RoutingProvider } from "@/lib/routing";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import * as capabilities from "@/lib/capabilities";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { SidebarDataProvider } from "@/hooks/useSidebarData";
import { conversationRegistry } from "@/store/conversationRegistry";
import { initChatStore, useChatStore } from "@/store/chatStore";
import { resetStreamSlotManager } from "@/store/streamSlots";
import { ChatPage } from "./ChatPage";

const initialStoreState = useChatStore.getState();
const notFound = () =>
  new Response(JSON.stringify({ code: "not_found", message: "Conversation not found" }), {
    status: 404,
    headers: { "Content-Type": "application/json" },
  });

beforeEach(() => {
  window.history.replaceState({}, "", "/c/conv_gone");
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      String(url).includes("/v1/sessions/conv_gone")
        ? Promise.resolve(notFound())
        : new Promise<Response>(() => {}),
    ),
  );
  vi.spyOn(capabilities, "getCachedServerInfo").mockReturnValue(FALLBACK_SERVER_INFO);
});

afterEach(() => {
  cleanup();
  useChatStore.getState().abortController?.abort();
  conversationRegistry.clear();
  resetStreamSlotManager();
  useChatStore.setState(initialStoreState, true);
  window.history.replaceState({}, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ChatPage on a chat that doesn't exist", () => {
  it("says the chat wasn't found and titles the tab so", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    initChatStore(qc);
    render(
      <QueryClientProvider client={qc}>
        <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
          <SidebarDataProvider>
            <BrowserRouter>
              <RoutingProvider value={reactRouterRouting}>
                <Routes>
                  <Route path="/c/:conversationId" element={<ChatPage />} />
                </Routes>
              </RoutingProvider>
            </BrowserRouter>
          </SidebarDataProvider>
        </CapabilitiesProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByRole("heading", { name: "Chat not found" })).toBeInTheDocument();
    expect(screen.queryByText(/conv_gone/)).toBeNull();
    await waitFor(() => expect(document.title).toBe("Chat not found"));
  });
});
