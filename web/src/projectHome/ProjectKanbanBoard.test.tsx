import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { Conversation } from "@/hooks/useConversations";
import type * as LastAssistantText from "@/lib/lastAssistantText";
import { writeProjectKanbanNestedCards } from "@/lib/projectKanbanPreferences";
import { KANBAN_COLUMNS } from "./projectKanban";
import { ProjectKanbanBoard } from "./ProjectKanbanBoard";

const viewport = vi.hoisted(() => ({ isMobile: false }));
vi.mock(import("@/hooks/useIsMobileViewport"), async (importOriginal) => ({
  ...(await importOriginal()),
  useIsMobileViewport: () => viewport.isMobile,
}));

vi.mock("@/lib/lastAssistantText", async (importOriginal) => ({
  ...(await importOriginal<typeof LastAssistantText>()),
  fetchPreviousAssistantMessage: vi.fn(async () => null),
}));

afterEach(() => {
  viewport.isMobile = false;
  cleanup();
  writeProjectKanbanNestedCards(false);
});

const family = { id: "family", representative_id: "head", pinned: false };
const session = (id: string, title: string, status: Conversation["status"]) =>
  ({
    id,
    title,
    status,
    created_at: 1,
    updated_at: 1,
    project_id: "project",
    family,
  }) as Conversation;

/** The board with its project and sessions already in the query cache, so nothing is fetched. */
function renderBoard({
  sessions = [
    session("head", "Review open PRs", "idle"),
    session("failed", "Review PR 101", "failed"),
    session("running", "Review PR 102", "running"),
  ],
  hasMore = false,
  ...props
}: { sessions?: Conversation[]; hasMore?: boolean } & Partial<
  ComponentProps<typeof ProjectKanbanBoard>
> = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  queryClient.setQueryData(["projects"], [{ id: "project", name: "Review PRs" }]);
  queryClient.setQueryData(["project-sessions", "Review PRs", "updated_at", false], {
    pages: [
      {
        data: sessions,
        has_more: hasMore,
        last_id: hasMore ? "cursor" : null,
      },
    ],
    pageParams: [undefined],
  });
  queryClient.setQueryData(["hosts", { includeSandbox: true }], []);
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <TooltipProvider>
          <ProjectKanbanBoard projectName="Review PRs" {...props} />
        </TooltipProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

// Each card's title, the first line of its body.
const titlesIn = (column: string) =>
  within(screen.getByTestId(`kanban-column-${column}`))
    .queryAllByTestId("kanban-card")
    .map((card) => card.querySelector("span.font-medium")?.textContent);

describe("ProjectKanbanBoard", () => {
  it.each([false, true])("says what goes in an empty project (phone: %s)", (isMobile) => {
    viewport.isMobile = isMobile;
    renderBoard({ sessions: [], newSessionAction: <button type="button">New session</button> });
    const empty = within(screen.getByTestId("project-empty"));
    expect(empty.getByRole("heading", { name: "No sessions yet" })).toBeVisible();
    expect(empty.getByText(/This project’s sessions show up here/)).toBeVisible();
    expect(empty.getByRole("button", { name: "New session" })).toBeVisible();
    // No lanes or tabs that would all read 0.
    expect(screen.queryByRole("tab")).toBeNull();
    expect(screen.queryByTestId("project-kanban-board")).toBeNull();
  });

  it("keeps the lanes when only the filter, or a page still to load, hides every session", () => {
    renderBoard({ searchQuery: "nothing matches" });
    expect(screen.queryByTestId("project-empty")).toBeNull();
    expect(screen.getAllByText("No matching sessions")).not.toHaveLength(0);
    cleanup();

    renderBoard({ sessions: [], hasMore: true });
    expect(screen.queryByTestId("project-empty")).toBeNull();
    expect(screen.getByRole("button", { name: "Load more sessions" })).toBeVisible();
  });

  it("marks the end of a phone's status tabs that runs past the edge", () => {
    viewport.isMobile = true;
    renderBoard();
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent?.replace(/\d+$/, ""));
    expect(tabs).toEqual([...KANBAN_COLUMNS]);
    const strip = screen.getByRole("tablist").parentElement!;
    Object.defineProperty(strip, "clientWidth", { configurable: true, value: 390 });
    Object.defineProperty(strip, "scrollWidth", { configurable: true, value: 520 });
    fireEvent.scroll(strip);
    expect(screen.getByTestId("lane-tabs-more-end")).toBeInTheDocument();
    expect(screen.queryByTestId("lane-tabs-more-start")).toBeNull();
  });

  it("regroups a mounted board when the nested-cards switch changes", () => {
    renderBoard();
    expect(titlesIn("Needs attention")).toEqual(["Review open PRs"]);
    expect(titlesIn("Working")).toEqual([]);

    act(() => writeProjectKanbanNestedCards(true));
    expect(titlesIn("Needs attention")).toEqual(["Review PR 101"]);
    expect(titlesIn("Working")).toEqual(["Review PR 102"]);
    expect(titlesIn("Done")).toEqual(["Review open PRs"]);

    act(() => writeProjectKanbanNestedCards(false));
    expect(titlesIn("Needs attention")).toEqual(["Review open PRs"]);
    expect(titlesIn("Done")).toEqual([]);
  });
});
