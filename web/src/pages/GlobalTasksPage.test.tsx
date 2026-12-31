import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expectSharedPageHeader } from "@/test/pageHeader";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { toast, Toaster } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ProjectSummary } from "@/hooks/useConversations";
import { authenticatedFetch } from "@/lib/identity";
import * as sessionsApi from "@/lib/sessionsApi";
import type { GlobalTask, GlobalTaskList, TaskApproval } from "@/lib/globalTasksApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { GlobalTasksPage } from "@/pages/GlobalTasksPage";
import { formatWhen, formatWhenFull } from "@/pages/globalTasks/taskWhen";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import { getFocusedTask, resetTaskFocusForTesting, useTaskDetailShown } from "@/store/taskFocus";

const viewport = vi.hoisted(() => ({ phone: false }));
vi.mock("@/hooks/useIsMobileViewport", () => ({ useIsMobileViewport: () => viewport.phone }));

vi.mock("@/lib/identity", () => ({
  authenticatedFetch: vi.fn(),
  // The New task picker names the viewer "you" in an agent's entry.
  getCurrentUserId: () => "owner@example.com",
  resolveIdentity: async () => undefined,
  subscribeIdentity: () => () => undefined,
}));

// The waiting session's prompt is read and answered through these; the rest stay real.
vi.mock("@/lib/sessionsApi", async (importActual) => ({
  ...(await importActual<typeof sessionsApi>()),
  getSession: vi.fn(),
  approve: vi.fn(),
}));

type SessionSnapshot = Awaited<ReturnType<typeof sessionsApi.getSession>>;

function snapshot(
  pendingElicitations: Record<string, unknown>[],
  permissionLevel: number | null = 4,
): SessionSnapshot {
  return { pendingElicitations, permissionLevel } as unknown as SessionSnapshot;
}

function gitCheckoutPrompt(extra: Record<string, unknown> = {}, id = "elicit_1") {
  return {
    elicitation_id: id,
    params: { message: "Claude wants to call **Bash**", mode: "form", ...extra },
  };
}

const fetchMock = vi.mocked(authenticatedFetch);
const now = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-launch",
    project_name: "Launch",
    title: "Task",
    latest_update: "",
    stage: { id: "in_progress", name: "Working", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "owner@example.com",
    owner_id: null,
    agent: null,
    target_date: null,
    created_at: now - 100,
    updated_at: now - 10,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

const listing: GlobalTaskList = {
  truncated: false,
  projects: [
    { id: "p-docs", name: "Docs", can_file: true },
    { id: "p-launch", name: "Launch", can_file: true },
    { id: "p-omni", name: "Omni", can_file: true },
  ],
  agents: [
    {
      id: "p-omni",
      name: "Omni",
      can_file: true,
      description: "Your chief of staff",
      builtin: "omni",
    },
  ],
  data: [
    task({ id: "t-working", title: "Draft the launch post", latest_update: "Outline done." }),
    task({
      id: "t-asked",
      number: 2,
      project_id: "p-docs",
      project_name: "Docs",
      title: "Pick the export format",
      needs_you: true,
      ask: { reason: "question", question: "CSV or JSON?", responders: ["owner@example.com"] },
    }),
    task({
      id: "t-omni",
      number: 5,
      project_id: "p-omni",
      project_name: "Omni",
      title: "Answer the release question",
      agent: "Omni",
      agent_id: "p-omni",
      agent_builtin: "omni",
    }),
    task({
      id: "t-late",
      number: 6,
      title: "Send the recap",
      agent: "Reviewer",
      target_date: "2020-01-02",
    }),
    task({
      id: "t-done",
      number: 3,
      title: "Old cleanup",
      state: "done",
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    }),
    task({
      id: "t-dropped",
      number: 4,
      title: "Dropped idea",
      state: "done",
      canceled: true,
      stage: { id: "dropped", name: "Dropped", is_complete: true, outcome: "cancelled" },
    }),
  ],
};

function respond(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function Location() {
  const location = useLocation();
  return <output data-testid="location">{location.pathname + location.search}</output>;
}

function DetailShown({ conversationId }: { conversationId: string }) {
  return <output data-testid="detail-shown">{String(useTaskDetailShown(conversationId))}</output>;
}

function renderPage({
  list = listing,
  omniThread = "c-omni",
  taskChat = "c-omni-task",
  omniAgents,
  sidebarProjects,
}: {
  list?: GlobalTaskList | (() => GlobalTaskList);
  omniThread?: string | null | "forbidden";
  /** The viewer's chat about any of Omni's tasks, or why they can't have one. */
  taskChat?: string | null | "forbidden";
  omniAgents?: Partial<OmniAgent>[];
  sidebarProjects?: ProjectSummary[];
} = {}) {
  fetchMock.mockImplementation(async (path, init) => {
    const url = String(path);
    if (url.startsWith("/v1/factory/tasks"))
      return respond(typeof list === "function" ? list() : list);
    if (url === "/v1/omni-agents" && omniAgents) return respond({ data: omniAgents });
    if (url === "/v1/sessions/projects" && sidebarProjects) return respond(sidebarProjects);
    if (/^\/v1\/omni-agents\/[^/]+\/activate$/.test(url)) return respond({ active: true });
    if (/^\/v1\/projects\/[^/]+\/factory$/.test(url) && init?.method === "PUT")
      return respond({ enabled: true });
    const chatOf = /^\/v1\/omni-agents\/p-omni\/tasks\/([^/]+)\/chat$/.exec(url);
    if (chatOf) {
      if (taskChat === "forbidden") {
        return new Response(JSON.stringify({ error: { code: "not_found" } }), { status: 404 });
      }
      return respond({ agent_id: "p-omni", ticket_id: chatOf[1], conversation_id: taskChat });
    }
    if (url === "/v1/omni-agents/p-omni/thread") {
      if (omniThread === "forbidden") {
        return new Response(JSON.stringify({ error: { code: "not_found" } }), { status: 404 });
      }
      return respond({ agent_id: "p-omni", conversation_id: omniThread });
    }
    if (init?.method === "POST") return respond({ id: "new", ticket: { id: "x" } });
    throw new Error(`unexpected ${url}`);
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={["/inbox"]}>
        <GlobalTasksPage />
        <Location />
        <DetailShown conversationId="c-omni-task" />
        <Toaster />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(sessionsApi.getSession).mockReset().mockResolvedValue(snapshot([]));
  vi.mocked(sessionsApi.approve).mockReset().mockResolvedValue({ queued: true });
});

afterEach(() => {
  viewport.phone = false;
  fetchMock.mockReset();
  toast.dismiss();
  resetTaskFocusForTesting();
  useSessionTasksActions.setState({ tasksTabToOpen: null });
});

describe("GlobalTasksPage", () => {
  it("renders the shared page header with its New task button", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    expectSharedPageHeader({
      title: "Tasks",
      subtitle: "Work you've handed to agents, and what they need from you.",
      newButton: "New task",
    });
  });

  it("puts Needs you on top, In progress next and folds Done with Canceled inside", async () => {
    renderPage();
    const needs = await screen.findByTestId("global-tasks-needs-you");
    expect(within(needs).getByText("Pick the export format")).toBeTruthy();
    expect(within(needs).getByText("CSV or JSON?")).toBeTruthy();
    const progress = screen.getByTestId("global-tasks-group-in-progress");
    expect(within(progress).getByText("Draft the launch post")).toBeTruthy();
    expect(within(progress).queryByText("Pick the export format")).toBeNull();
    const list = screen.getByTestId("global-tasks-list");
    expect(list.firstElementChild).toBe(needs);

    const done = screen.getByTestId("global-tasks-done");
    expect(within(done).getByText("Done")).toBeTruthy();
    // One done and one canceled: the canceled one is listed but not counted as done.
    expect(within(done).getByText("1")).toBeTruthy();
    // Done folds by default; its toggle says how many it holds.
    expect(within(done).getByTestId("task-group-toggle-done")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(within(done).queryByText("Old cleanup")).toBeNull();
    fireEvent.click(within(done).getByTestId("task-group-toggle-done"));
    expect(within(done).getByText("Old cleanup")).toBeTruthy();
    // A canceled row's state icon says so; no word on the line does.
    expect(within(done).getByRole("img", { name: "Canceled" })).toBeTruthy();
    expect(fetchMock.mock.calls.map(([path]) => path)).toContain(
      "/v1/factory/tasks?show=mine&done_days=365",
    );
  });

  it("labels each task with the state its agent's Tasks panel shows, not its board stage", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-open",
            title: "Draft the sharing note",
            stage: { id: "open", name: "To do", is_complete: false, outcome: null },
          }),
          task({ id: "t-working", title: "Draft the launch post" }),
          task({ id: "t-paused", title: "Index the archive", paused: "budget" }),
        ],
      },
    });
    // Under the In progress heading the rows don't repeat it.
    const open = await screen.findByTestId("global-task-t-open");
    expect(within(open).queryByTestId("task-row-state-t-open")).toBeNull();
    expect(open).not.toHaveTextContent("To do");
    // Grouped by project, In progress is still every open row's default, so no pill says it.
    const user = userEvent.setup();
    await user.click(screen.getByTestId("global-tasks-display"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Project" }));
    expect(screen.queryByTestId("task-row-state-t-open")).toBeNull();
    expect(screen.getByTestId("global-task-t-open")).not.toHaveTextContent("In progress");
    const working = screen.getByTestId("global-task-t-working");
    expect(within(working).queryByTestId("task-row-state-t-working")).toBeNull();
    expect(working).not.toHaveTextContent("In progress");
    expect(working).not.toHaveTextContent("Working");
    const paused = screen.getByTestId("global-task-t-paused");
    expect(paused).not.toHaveTextContent("Paused");
    expect(within(paused).queryByTestId("task-row-state-t-paused")).toBeNull();
  });

  it("groups by project or agent without repeating the state, agent tasks last", async () => {
    renderPage();
    const user = userEvent.setup();
    await screen.findByTestId("global-task-t-omni");
    await user.click(screen.getByTestId("global-tasks-display"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Project" }));
    const list = screen.getByTestId("global-tasks-list");
    const headings = within(list)
      .getAllByRole("heading")
      .map((heading) => heading.textContent?.replace(/\d+$/, ""));
    expect(headings).toEqual(["Needs you", "Launch", "No project (agent tasks)", "Done"]);
    expect(within(list).queryByText("In progress")).toBeNull();
    // A project group mixes states, so its header shows the sidebar's folder, not a state icon.
    for (const key of ["p-launch", "__no_project__"]) {
      const toggle = within(list).getByTestId(`task-group-toggle-group-${key}`);
      expect(toggle.querySelector("svg.lucide-folder")).not.toBeNull();
      expect(within(toggle).queryByRole("img")).toBeNull();
    }
    expect(
      within(screen.getByTestId("global-tasks-group-__no_project__")).getByText(
        "Answer the release question",
      ),
    ).toBeTruthy();

    await user.click(screen.getByTestId("global-tasks-display"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Agent" }));
    expect(
      within(list)
        .getAllByRole("heading")
        .map((heading) => heading.textContent?.replace(/\d+$/, "")),
    ).toContain("Omni");
    expect(within(list).queryByText("In progress")).toBeNull();
    for (const toggle of within(list).getAllByTestId(/^task-group-toggle-group-/)) {
      expect(within(toggle).queryByRole("img")).toBeNull();
    }
  });

  it("offers Group by Project only when a task has a project", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-omni",
            project_id: "p-omni",
            project_name: "Omni",
            title: "Answer the release question",
            agent: "Omni",
            agent_id: "p-omni",
            agent_builtin: "omni",
          }),
        ],
      },
    });
    await screen.findByTestId("global-task-t-omni");
    const user = userEvent.setup();
    await user.click(screen.getByTestId("global-tasks-display"));
    expect(await screen.findByRole("menuitemradio", { name: "State" })).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: "Agent" })).toBeTruthy();
    expect(screen.queryByRole("menuitemradio", { name: "Project" })).toBeNull();
  });

  it("shows a handed-off task's agent and start, with no Stuck pill on a stalled one", async () => {
    const handOff = { agent: "Builder", session_id: "s-1", since: 0, stalled: false };
    renderPage({
      list: {
        ...listing,
        data: [
          task({ id: "t-waiting", title: "Draft notes", hand_off: { ...handOff, started: false } }),
          task({
            id: "t-stalled",
            title: "Renew the certificate",
            stuck: true,
            stuck_reason: "Builder hasn't started it after 6 min",
            hand_off: { ...handOff, started: false, stalled: true },
          }),
        ],
      },
    });
    const waiting = await screen.findByTestId("global-task-t-waiting");
    expect(waiting.getAttribute("title")).toMatch(/^Handed to Builder, not started yet/);
    expect(screen.queryByTestId("task-row-stuck-t-waiting")).toBeNull();
    expect(screen.queryByTestId("task-row-stuck-t-stalled")).toBeNull();
    expect(screen.getByTestId("global-task-t-stalled")).not.toHaveTextContent(/Stuck/);
    // The hand-off is the row's hover; the stuck reason doesn't replace it there.
    const stalled = screen.getByTestId("global-task-t-stalled");
    expect(stalled.getAttribute("title")).toMatch(/^Handed to Builder, not started yet/);
    expect(stalled.getAttribute("title")).not.toContain("hasn't started it after 6 min");
  });

  it("shows a task nobody has picked up as To do in every grouping, apart from started work", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-waiting",
            title: "Ask me red or green",
            stage: { id: "open", name: "To do", is_complete: false, outcome: null },
            started: false,
          }),
          task({
            id: "t-handed",
            title: "Hide the composer's extra row",
            hand_off: {
              agent: "Builder",
              session_id: null,
              started: false,
              since: 0,
              stalled: false,
            },
          }),
          task({ id: "t-working", title: "Draft the plan" }),
        ],
      },
    });
    const icon = (id: string) =>
      within(screen.getByTestId(`global-task-${id}`))
        .getByRole("img", { name: /^(To do|In progress|Needs you)$/ })
        .getAttribute("aria-label");
    await screen.findByTestId("global-task-t-waiting");
    // Grouped by state, it sits under To do, after the work in progress.
    const toDo = screen.getByTestId("global-tasks-group-to-do");
    expect(within(toDo).getByTestId("global-task-t-waiting")).toBeInTheDocument();
    expect(within(toDo).getByTestId("global-task-t-handed")).toBeInTheDocument();
    expect(
      within(screen.getByTestId("global-tasks-group-in-progress")).getByTestId(
        "global-task-t-working",
      ),
    ).toBeInTheDocument();
    const expected = { "t-waiting": "To do", "t-handed": "To do", "t-working": "In progress" };
    for (const [id, label] of Object.entries(expected)) expect(icon(id)).toBe(label);
    // Grouped by project or agent, the row's icon still tells it apart; no state word is added.
    const user = userEvent.setup();
    const groupBy = async (grouping: string) => {
      await user.click(screen.getByTestId("global-tasks-display"));
      await user.click(await screen.findByRole("menuitemradio", { name: grouping }));
      expect(screen.queryByTestId("global-tasks-group-to-do")).toBeNull();
      for (const [id, label] of Object.entries(expected)) expect(icon(id)).toBe(label);
      expect(screen.getByTestId("global-task-t-waiting")).not.toHaveTextContent("To do");
    };
    await groupBy("Project");
    await groupBy("Agent");
  });

  it("gives every row its title, then its agent and when it last moved in their cells", async () => {
    const updated_at = Date.UTC(2026, 11, 28, 12) / 1000;
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-dated",
            title: "UX test: pick a demo color for the launch page header",
            target_date: "2026-12-31",
          }),
          task({
            id: "t-undated",
            title: "UX test: open task sheet",
            agent: "Omni",
            agent_id: "p-omni",
            agent_builtin: "omni",
            updated_at,
          }),
        ],
      },
    });
    const dated = await screen.findByTestId("global-task-t-dated");
    // The title truncates to one line in a wide list and wraps in a narrow one.
    const title = within(dated).getByTestId("task-row-title-text-t-dated");
    expect(title).toHaveClass("truncate", "@max-[640px]:whitespace-normal");
    expect(title).toHaveClass("font-medium");
    // Nothing else sits under the title until a question asks for it.
    expect(within(dated).queryByTestId("task-row-subtitle-t-dated")).toBeNull();
    // The date cell shows when the task last moved, with the full date on hover.
    const when = screen.getByTestId("task-row-when-t-undated");
    expect(when).toHaveTextContent(formatWhen(updated_at));
    expect(when).toHaveAttribute("title", formatWhenFull(updated_at));
    expect(screen.getByTestId("task-row-agent-t-undated")).toHaveAttribute("title", "Omni");
  });

  it("puts every flag beside the title, and none says Stuck", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-stalled",
            stuck: true,
            stuck_reason: "Builder hasn't started it after 6 min",
            hand_off: {
              agent: "Builder",
              session_id: "s-1",
              since: 0,
              started: false,
              stalled: true,
            },
            target_date: "2020-01-02",
          }),
          task({ id: "t-stuck", number: 2, stuck: true }),
          task({ id: "t-late", number: 3, target_date: "2020-01-02" }),
        ],
      },
    });
    await screen.findByTestId("task-row-overdue-t-stalled");
    // The flags sit in the title cell, whatever the row has.
    for (const id of ["t-stalled", "t-late"]) {
      expect(screen.getByTestId(`task-row-title-${id}`)).toContainElement(
        screen.getByTestId(`task-row-overdue-${id}`),
      );
    }
    // Muted chips: the pink accent is only for what waits on the viewer.
    const pill = screen.getByTestId("task-row-overdue-t-stalled");
    expect(pill).toHaveClass("rounded-full", "text-muted-foreground");
    expect(pill).not.toHaveClass("bg-pink-600");
    expect(screen.getByTestId("global-tasks-list")).not.toHaveTextContent(/Stuck/);
    // Who it went to is in the row's hover, not a chip.
    expect(screen.getByTestId("global-task-t-stalled").getAttribute("title")).toMatch(
      /^Handed to Builder, not started/,
    );
    expect(screen.queryByTestId("task-row-subtitle-t-stalled")).toBeNull();
  });

  it("gives the list a page of reading width", async () => {
    renderPage();
    const list = await screen.findByTestId("global-tasks-list");
    expect(list.parentElement).toHaveClass("max-w-5xl");
    expect(list.parentElement).not.toHaveClass("max-w-4xl", "max-w-6xl");
  });

  it("names a long agent in full in its cell's tooltip, with no name on the row", async () => {
    const long = "Growth Marketing Manager for Launches";
    renderPage({
      list: { ...listing, data: [task({ id: "t-long", agent: long, agent_id: "a-1" })] },
    });
    expect(await screen.findByTestId("task-row-agent-t-long")).toHaveAttribute("title", long);
    expect(screen.getByTestId("global-task-t-long")).not.toHaveTextContent(long);
  });

  it("dates each row by when it last moved, and flags a passed target date as Overdue", async () => {
    const updated_at = Date.UTC(2026, 10, 18, 12) / 1000;
    renderPage({
      list: {
        ...listing,
        data: [
          task({ id: "t-dated", target_date: "2099-12-31", updated_at }),
          task({ id: "t-late", number: 3, target_date: "2020-01-02", updated_at }),
        ],
      },
    });
    // A target date isn't shown on the row; the date cell is when the task last moved.
    expect(await screen.findByTestId("task-row-when-t-dated")).toHaveTextContent(
      formatWhen(updated_at),
    );
    expect(screen.getByTestId("task-row-when-t-late")).toHaveTextContent(formatWhen(updated_at));
    // A passed target date is flagged with a pill.
    expect(screen.getByTestId("task-row-overdue-t-late")).toHaveTextContent("Overdue");
    expect(screen.queryByTestId("task-row-overdue-t-dated")).toBeNull();
  });

  it("counts in the filter menus the rows the list shows, as Done folds and unfolds", async () => {
    renderPage();
    const user = userEvent.setup();
    const done = await screen.findByTestId("global-tasks-done");
    const unassigned = async () => {
      await user.click(screen.getByTestId("global-tasks-filter"));
      await user.click(await screen.findByTestId("global-tasks-filter-agent"));
      const item = await screen.findByRole("menuitemcheckbox", { name: /Unassigned/ });
      const text = item.textContent;
      await user.keyboard("{Escape}{Escape}");
      return text;
    };
    expect(await unassigned()).toBe("Unassigned2");
    await user.click(within(done).getByTestId("task-group-toggle-done"));
    expect(await unassigned()).toBe("Unassigned4");
    await user.click(within(done).getByTestId("task-group-toggle-done"));
    expect(await unassigned()).toBe("Unassigned2");
  });

  it("opens New task with a tall brief box and one calendar icon", async () => {
    renderPage();
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    expect(await screen.findByTestId("new-task-description")).toHaveClass("min-h-30");
    const date = screen.getByTestId("new-task-target-date");
    // The browser's button is see-through and covers our icon.
    expect(date).toHaveClass("[&::-webkit-calendar-picker-indicator]:bg-none");
    expect(date.closest("label")!.querySelectorAll("svg")).toHaveLength(1);
  });

  it("makes the toolbar's controls full tap targets on a phone", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-list");
    for (const id of ["new", "show", "filter", "display"]) {
      expect(screen.getByTestId(`global-tasks-${id}`)).toHaveClass("max-md:h-11");
    }
  });

  it("sizes the search box, every menu row and New task's controls for a thumb", async () => {
    renderPage();
    const user = userEvent.setup();
    await screen.findByTestId("global-tasks-list");
    expect(screen.getByTestId("global-tasks-search")).toHaveClass("max-md:h-11");
    const expectMenuRowsSized = async (id: string) => {
      await user.click(screen.getByTestId(`global-tasks-${id}`));
      const rows = await screen.findAllByRole("menuitemradio");
      for (const row of rows) expect(row).toHaveClass("mobile-touch-target");
      await user.keyboard("{Escape}");
    };
    await expectMenuRowsSized("show");
    await expectMenuRowsSized("display");
    await user.click(screen.getByTestId("global-tasks-new"));
    expect(await screen.findByTestId("new-task-title")).toHaveClass("mobile-touch-target");
    expect(screen.getByTestId("new-task-create")).toHaveClass("mobile-touch-target");
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveClass("mobile-touch-target");
  });

  it("on a phone, opens a filter's choices in the Filter menu's place", async () => {
    viewport.phone = true;
    const name = "Organize and keep moving the long migration for every service we run";
    renderPage({
      list: {
        ...listing,
        data: [
          ...listing.data,
          task({ id: "t-long", number: 9, project_id: "p-long", project_name: name }),
        ],
      },
    });
    const user = userEvent.setup();
    await screen.findByTestId("global-tasks-list");
    await user.click(screen.getByTestId("global-tasks-filter"));
    await user.click(await screen.findByTestId("global-tasks-filter-project"));
    expect(screen.getAllByRole("menu")).toHaveLength(1);
    expect(screen.queryByTestId("global-tasks-filter-agent")).toBeNull();
    const row = await screen.findByRole("menuitemcheckbox", { name: new RegExp(name) });
    expect(row).toHaveClass("mobile-touch-target");
    expect(within(row).getByText(name)).toHaveClass("line-clamp-2");
    await user.click(screen.getByTestId("global-tasks-filter-back"));
    expect(await screen.findByTestId("global-tasks-filter-agent")).toBeInTheDocument();
  });

  it("offers no filter value with nothing in the list, unless it's picked", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          ...listing.data,
          task({
            id: "t-shelved",
            number: 9,
            project_id: "p-shelved",
            project_name: "Shelved",
            state: "done",
            stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
          }),
        ],
      },
    });
    const user = userEvent.setup();
    await screen.findByTestId("global-tasks-list");
    await user.click(screen.getByTestId("global-tasks-filter"));
    await user.click(await screen.findByTestId("global-tasks-filter-project"));
    await screen.findByRole("menuitemcheckbox", { name: /Launch/ });
    expect(screen.queryByRole("menuitemcheckbox", { name: /Shelved/ })).toBeNull();
  });

  it("keeps a picked value with nothing listed, and one just unpicked until the menu closes", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          ...listing.data,
          task({
            id: "t-shelved",
            number: 9,
            project_id: "p-shelved",
            project_name: "Shelved",
            state: "done",
            stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
          }),
        ],
      },
    });
    const user = userEvent.setup();
    const shelved = () => screen.queryByRole("menuitemcheckbox", { name: /Shelved/ });
    const openProjects = async () => {
      await user.click(screen.getByTestId("global-tasks-filter"));
      await user.click(await screen.findByTestId("global-tasks-filter-project"));
      await screen.findByRole("menuitemcheckbox", { name: /No project/ });
    };
    const foldDone = async () =>
      user.click(
        within(await screen.findByTestId("global-tasks-done")).getByTestId(
          "task-group-toggle-done",
        ),
      );
    await foldDone();
    await openProjects();
    fireEvent.click(shelved()!);
    await user.keyboard("{Escape}{Escape}");
    await foldDone();
    await openProjects();
    // Its only task is folded away, but it's picked, so it's still offered.
    expect(shelved()).toHaveAttribute("aria-checked", "true");
    fireEvent.click(shelved()!);
    expect(shelved()).toHaveAttribute("aria-checked", "false");
    await user.keyboard("{Escape}{Escape}");
    await openProjects();
    expect(shelved()).toBeNull();
  });

  it("answers a question in place by commenting on its ticket", async () => {
    renderPage();
    const needs = await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(within(needs).getByRole("button", { name: "Reply" }));
    await userEvent.type(within(needs).getByLabelText("Reply to Pick the export format"), "JSON");
    await userEvent.click(within(needs).getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-docs/tickets/t-asked/comments" &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).text === "JSON",
        ),
      ).toBe(true),
    );
  });

  function gatedTask(overrides: Partial<GlobalTask> = {}): GlobalTask {
    return task({
      id: "t-gated",
      title: "Move the buttons",
      needs_you: true,
      approval: {
        session_id: "c-worker",
        action: "approve git checkout",
        elicitation_id: "elicit_1",
      },
      ...overrides,
    });
  }

  it("keeps a row's time and Reply at 4.5:1: the link pink, and the title's color when shaded", async () => {
    renderPage({ list: () => ({ ...listing, data: [gatedTask()] }) });
    const row = await screen.findByTestId("global-task-t-gated");
    expect(row).toHaveClass("group/task-row", "hover:bg-muted");
    expect(screen.getByTestId("task-row-when-t-gated")).toHaveClass(
      "text-muted-foreground",
      "group-hover/task-row:text-foreground",
      "group-data-open/task-row:text-foreground",
    );
    const reply = screen.getByTestId("task-row-reply-t-gated");
    expect(reply).toHaveClass("bg-link", "text-primary-foreground");
    expect(reply).not.toHaveClass("bg-primary");
  });

  it("approves a task's permission prompt from its row, and the row leaves Needs you", async () => {
    vi.mocked(sessionsApi.getSession)
      .mockResolvedValueOnce(snapshot([gitCheckoutPrompt()]))
      .mockResolvedValue(snapshot([]));
    let answered = false;
    vi.mocked(sessionsApi.approve).mockImplementation(async () => {
      answered = true;
      return { queued: true };
    });
    renderPage({ list: () => ({ ...listing, data: answered ? [] : [gatedTask()] }) });
    const needs = await screen.findByTestId("global-tasks-needs-you");
    expect(screen.getByTestId("task-row-question-t-gated")).toHaveTextContent(
      "Waiting on you · approve git checkout",
    );
    // The answers wait behind the row's Reply.
    await userEvent.click(within(needs).getByTestId("task-row-reply-t-gated"));
    await userEvent.click(await within(needs).findByRole("button", { name: "Approve" }));
    expect(sessionsApi.approve).toHaveBeenCalledWith("c-worker", "elicit_1", { action: "accept" });
    await waitFor(() => expect(screen.queryByTestId("global-task-t-gated")).toBeNull());
  });

  it("words a tool approval as the chat does, wraps it, and sizes its buttons for touch", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          gatedTask({
            approval: {
              session_id: "c-worker",
              action: "approve mcp__omnigent_factory__ticket_update",
              tool_name: "mcp__omnigent_factory__ticket_update",
              elicitation_id: "elicit_1",
              through_agent: true,
              yes_no: true,
            },
          }),
        ],
      },
    });
    const row = await screen.findByTestId("global-task-t-gated");
    const wait = within(row).getByTestId("task-row-question-t-gated");
    expect(wait).toHaveTextContent("Waiting on you · approve update ticket");
    // A narrow list wraps the question; the tool id never shows.
    expect(wait.className).toContain("@max-[640px]:whitespace-normal");
    expect(row).not.toHaveTextContent("mcp__");
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    for (const name of ["Approve", "Reject"]) {
      // Drawn at the desktop size, with a 44px hit area around it on a phone.
      expect(within(row).getByRole("button", { name })).toHaveClass("mobile-hit-area");
    }
  });

  it("denies a native harness's prompt with the delivery attempt its card would send", async () => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue(
      snapshot([gitCheckoutPrompt({ native_delivery: { state: "ready", attempt: "att-1" } })]),
    );
    renderPage({ list: { ...listing, data: [gatedTask()] } });
    const row = await screen.findByTestId("global-task-t-gated");
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    await userEvent.click(await within(row).findByRole("button", { name: "Reject" }));
    expect(sessionsApi.approve).toHaveBeenCalledWith("c-worker", "elicit_1", {
      action: "decline",
      _meta: { native_delivery_attempt: "att-1" },
    });
    // Until the harness takes it, the row says so instead of offering the buttons again.
    expect(await within(row).findByText("Rejecting…")).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("opens the session to answer a prompt that asks more than yes or no", async () => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue(
      snapshot([
        gitCheckoutPrompt({
          ask_user_question: {
            questions: [
              {
                question: "Which branch?",
                header: "Branch",
                multiSelect: false,
                options: [
                  { label: "main", description: "" },
                  { label: "dev", description: "" },
                ],
              },
            ],
          },
        }),
      ]),
    );
    renderPage({ list: { ...listing, data: [gatedTask()] } });
    const needs = await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(within(needs).getByTestId("task-row-reply-t-gated"));
    await waitFor(() =>
      expect(screen.getByTestId("answer-t-gated")).toHaveAttribute("data-prompt-read"),
    );
    // Nothing on the ticket to approve, and the question needs its own card.
    expect(within(needs).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(needs).queryByRole("button", { name: "Reject" })).toBeNull();
    await userEvent.click(within(needs).getByRole("button", { name: "Review" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/c/c-worker");
  });

  function agentGatedTask(approval: Partial<TaskApproval> = {}): GlobalTask {
    return gatedTask({
      approval: {
        session_id: "c-worker",
        action: "approve git push",
        elicitation_id: "elicit_1",
        project_id: "p-agent",
        ticket_id: "t-step",
        through_agent: true,
        yes_no: true,
        native_delivery_attempt: "att-1",
        ...approval,
      },
    });
  }

  it("answers an agent task's prompt through the agent, without reading the worker", async () => {
    let answered = false;
    renderPage({ list: () => ({ ...listing, data: answered ? [] : [agentGatedTask()] }) });
    const row = await screen.findByTestId("global-task-t-gated");
    expect(within(row).getByTestId("task-row-question-t-gated")).toHaveTextContent(
      "Waiting on you · approve git push",
    );
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    // The worker's session runs as the agent, so there's nothing for the person to open.
    expect(within(row).queryByRole("button", { name: "Review" })).toBeNull();
    fetchMock.mockClear();
    const posted = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (path, init) => {
      if (String(path).endsWith("/prompt")) answered = true;
      return posted(path, init);
    });
    await userEvent.click(within(row).getByRole("button", { name: "Approve" }));
    const call = fetchMock.mock.calls.find(([path]) => String(path).endsWith("/prompt"));
    expect(call?.[0]).toBe("/v1/omni-agents/p-agent/tasks/t-step/prompt");
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      elicitation_id: "elicit_1",
      action: "accept",
      native_delivery_attempt: "att-1",
    });
    expect(sessionsApi.getSession).not.toHaveBeenCalled();
    expect(sessionsApi.approve).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByTestId("global-task-t-gated")).toBeNull());
  });

  it("offers no approve or reject for an agent task's prompt that asks for more", async () => {
    renderPage({ list: { ...listing, data: [agentGatedTask({ yes_no: false })] } });
    const row = await screen.findByTestId("global-task-t-gated");
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    expect(within(row).getByText("Needs more than approve or reject")).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Reject" })).toBeNull();
  });

  it("offers only the answer an unconfirmed delivery must repeat", async () => {
    renderPage({
      list: { ...listing, data: [agentGatedTask({ native_delivery_action: "accept" })] },
    });
    const row = await screen.findByTestId("global-task-t-gated");
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    expect(within(row).getByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Reject" })).toBeNull();
  });

  it.each([
    ["a newer prompt than the one the row names", snapshot([gitCheckoutPrompt({}, "elicit_2")])],
    ["a session the viewer can only read", snapshot([gitCheckoutPrompt()], 1)],
  ])("only opens the session for %s", async (_case, waiting) => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue(waiting);
    renderPage({ list: { ...listing, data: [gatedTask()] } });
    const row = await screen.findByTestId("global-task-t-gated");
    await userEvent.click(within(row).getByTestId("task-row-reply-t-gated"));
    const answer = await screen.findByTestId("answer-t-gated");
    await waitFor(() => expect(answer).toHaveAttribute("data-prompt-read"));
    expect(within(answer).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(answer).queryByRole("button", { name: "Reject" })).toBeNull();
    expect(within(answer).getByRole("button", { name: "Review" })).toBeInTheDocument();
    expect(sessionsApi.approve).not.toHaveBeenCalled();
  });

  it("shows an agent's own task with no project, and flags a passed target date", async () => {
    renderPage();
    const omni = await screen.findByTestId("global-task-t-omni");
    expect(within(omni).getByTestId("task-row-agent-t-omni")).toHaveAttribute("title", "Omni");
    expect(omni).not.toHaveTextContent("Launch");
    const late = screen.getByTestId("global-task-t-late");
    expect(within(late).getByText("Overdue")).toBeTruthy();
    expect(within(late).getByTestId("task-row-agent-t-late")).toHaveAttribute("title", "Reviewer");
    expect(within(omni).queryByText("Overdue")).toBeNull();
  });

  it("opens an agent's task in your own chat about it, focused on the task", async () => {
    renderPage();
    const row = await screen.findByTestId("global-task-t-omni");
    // The list reads its boards' stages for the row menus; opening the task reads nothing more.
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/factory"))).toBe(true),
    );
    const boardReads = () =>
      fetchMock.mock.calls.filter(([path]) => String(path).includes("/projects/p-omni")).length;
    const readsBeforeOpen = boardReads();
    fireEvent.click(row);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/c/c-omni-task"));
    // The thread with the agent isn't focused on it.
    expect(getFocusedTask("c-omni")).toBeNull();
    expect(getFocusedTask("c-omni-task")).toEqual({
      projectId: "p-omni",
      ticketId: "t-omni",
      number: 5,
      title: "Answer the release question",
    });
    expect(screen.getByTestId("detail-shown").textContent).toBe("true");
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBe("c-omni-task");
    expect(boardReads()).toBe(readsBeforeOpen);
  });

  it("starts a chat with the agent when you have no thread with it yet", async () => {
    renderPage({ omniThread: null, taskChat: null });
    fireEvent.click(await screen.findByTestId("global-task-t-omni"));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/?project=Omni&agent=p-omni"),
    );
    expect(getFocusedTask("c-omni")).toBeNull();
  });

  it("keeps an agent's task on its board when you can't chat with the agent", async () => {
    // The server refuses both reads for an agent the viewer can't chat with.
    renderPage({ taskChat: "forbidden", omniThread: "forbidden" });
    fireEvent.click(await screen.findByTestId("global-task-t-omni"));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/projects/p-omni/T-5"),
    );
    expect(getFocusedTask("c-omni")).toBeNull();
  });

  it("opens a project's task on its project page", async () => {
    renderPage();
    fireEvent.click(await screen.findByTestId("global-task-t-working"));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/projects/p-launch/T-1"),
    );
    expect(fetchMock.mock.calls.some(([path]) => /\/(thread|chat)$/.test(String(path)))).toBe(
      false,
    );
  });

  it("says why a task its agent's monthly limit holds back is paused in its hover, not on the row", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({ id: "t-paused", title: "Rebuild the docs index", paused: "budget" }),
          task({ id: "t-going", title: "Write the changelog" }),
        ],
      },
    });
    const paused = await screen.findByTestId("global-task-t-paused");
    // Rows carry no state pills; the reason is the hover's first part.
    expect(paused).not.toHaveTextContent("Paused");
    expect(paused.getAttribute("title")).toMatch(
      /^Paused: its agent reached its monthly spend limit/,
    );
    expect(screen.getByTestId("global-task-t-going").getAttribute("title") ?? "").not.toContain(
      "Paused",
    );
  });

  it("puts the answer inside the row's Reply panel, under its question", async () => {
    renderPage();
    const row = await screen.findByTestId("global-task-t-asked");
    // Nothing is answered until Reply opens the answers.
    expect(within(row).queryByTestId("answer-t-asked")).toBeNull();
    await userEvent.click(within(row).getByTestId("task-row-reply-t-asked"));
    expect(within(row).getByTestId("task-row-reply-panel-t-asked")).toContainElement(
      within(row).getByTestId("answer-t-asked"),
    );
  });

  it("offers a long choice as a chip in place, never sending you to the task", async () => {
    const title =
      "Decide whether the spring release ships with the new billing page or waits a week";
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-long",
            title,
            needs_you: true,
            ask: {
              reason: "question",
              question: "Ship now or wait?",
              options: ["Ship it with the new billing page", "Wait until next week"],
              responders: [],
            },
          }),
          task({ id: "t-plain", title: "Write the changelog" }),
        ],
      },
    });
    const row = await screen.findByTestId("global-task-t-long");
    expect(within(row).getByText(title)).toBeInTheDocument();
    await userEvent.click(within(row).getByTestId("task-row-reply-t-long"));
    // Every choice is a chip, however long, and the box takes anything else.
    const answer = within(row).getByTestId("answer-t-long");
    expect(
      within(answer)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Ship it with the new billing page", "Wait until next week", "Send"]);
    expect(within(answer).getByPlaceholderText("Something else…")).toBeInTheDocument();
    expect(screen.getByTestId("location").textContent).toBe("/inbox");
  });

  it("offers every choice as a chip, and sends the one picked as the reply", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-two",
            title: "Pick the color",
            needs_you: true,
            ask: {
              reason: "question",
              question: "Red or green?",
              options: ["Red", "Green"],
              responders: [],
            },
          }),
          task({
            id: "t-three",
            number: 2,
            title: "Pick the size",
            needs_you: true,
            ask: {
              reason: "question",
              question: "Which size?",
              options: ["Small", "Medium", "Large"],
              responders: [],
            },
          }),
        ],
      },
    });
    await userEvent.click(
      within(await screen.findByTestId("global-task-t-two")).getByTestId("task-row-reply-t-two"),
    );
    const two = within(screen.getByTestId("answer-t-two"));
    expect(two.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Red",
      "Green",
      "Send",
    ]);
    const red = two.getByRole("button", { name: "Red" });
    // The choices use the readable link colour, never the pink of a waiting approval.
    expect(red).toHaveClass("text-link");
    expect(red).not.toHaveClass("bg-pink-600");
    // A choice still wraps rather than running past the list.
    expect(red).toHaveClass("whitespace-normal", "max-w-full", "h-auto");

    await userEvent.click(
      within(await screen.findByTestId("global-task-t-three")).getByTestId(
        "task-row-reply-t-three",
      ),
    );
    const three = within(screen.getByTestId("answer-t-three"));
    expect(three.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Small",
      "Medium",
      "Large",
      "Send",
    ]);
    await userEvent.click(three.getByRole("button", { name: "Large" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-launch/tickets/t-three/comments" &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).text === "Large",
        ),
      ).toBe(true),
    );
  });

  it("opens Reply as a box in place below the row's text", async () => {
    renderPage();
    const row = await screen.findByTestId("global-task-t-asked");
    expect(row).toHaveClass("flex-col");
    await userEvent.click(within(row).getByRole("button", { name: "Reply" }));
    const panel = within(row).getByTestId("task-row-reply-panel-t-asked");
    expect(row.lastElementChild).toBe(panel);
    expect(within(panel).getByLabelText("Reply to Pick the export format")).toBeInTheDocument();
    expect(screen.getByTestId("location").textContent).toBe("/inbox");
  });

  it("signs off a pull request with its two choices, never asking for a commit", async () => {
    const signOff = {
      id: "approved",
      name: "Technical review",
      stages: [],
      applies: true,
      recorded: false,
      scope: "commit",
      eligible: true,
      action: "approve",
      unavailable_reason: null,
    };
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-pr",
            title: "Ship the export",
            needs_you: true,
            ask: { reason: "approved", question: "Please review the export PR", responders: [] },
          }),
        ],
      },
    });
    const listed = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (path, init) => {
      if (String(path).endsWith("/tickets/t-pr/sign-offs")) {
        return respond({
          snapshot: "a".repeat(64),
          last_position: 1,
          pending: [signOff],
          approvals: [signOff],
          stored_commits: [],
        });
      }
      return listed(path, init);
    });
    await userEvent.click(
      within(await screen.findByTestId("global-task-t-pr")).getByTestId("task-row-reply-t-pr"),
    );
    const answer = within(await screen.findByTestId("answer-t-pr"));
    expect(answer.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Looks good, sign it off",
      "I have changes",
    ]);
    await userEvent.click(answer.getByRole("button", { name: "Looks good, sign it off" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) => String(path).endsWith("/sign-offs") && init?.method === "POST",
        ),
      ).toBe(true),
    );
    const posted = fetchMock.mock.calls.find(
      ([path, init]) => String(path).endsWith("/sign-offs") && init?.method === "POST",
    );
    // The server reads the pull request's current head, so no SHA goes with it.
    expect(JSON.parse(String(posted?.[1]?.body))).toEqual({
      key: "approved",
      snapshot: "a".repeat(64),
    });

    await userEvent.click(answer.getByRole("button", { name: "I have changes" }));
    expect(answer.getByLabelText("Reply to Ship the export")).toBeInTheDocument();
    expect(answer.queryByRole("button", { name: "I have changes" })).toBeNull();
    await userEvent.type(answer.getByLabelText("Reply to Ship the export"), "Rename it");
    expect(answer.getByRole("button", { name: "Looks good, sign it off" })).toBeDisabled();
  });

  it("searches the list by title", async () => {
    renderPage();
    await screen.findByTestId("global-task-t-working");
    await userEvent.type(screen.getByTestId("global-tasks-search"), "LAUNCH");
    expect(screen.getByTestId("global-task-t-working")).toBeInTheDocument();
    // Its project is Launch too, but only titles are searched.
    expect(screen.queryByTestId("global-task-t-late")).toBeNull();
    expect(screen.queryByTestId("global-task-t-asked")).toBeNull();
    await userEvent.clear(screen.getByTestId("global-tasks-search"));
    expect(await screen.findByTestId("global-task-t-asked")).toBeInTheDocument();
    expect(screen.getByTestId("global-task-t-late")).toBeInTheDocument();
  });

  it("says when a search matches nothing, not that there are no tasks", async () => {
    renderPage();
    await screen.findByTestId("global-task-t-working");
    await userEvent.type(screen.getByTestId("global-tasks-search"), "zzz nothing");
    expect(screen.getByTestId("global-tasks-empty")).toHaveTextContent(
      "No tasks match your search.",
    );
  });

  it("announces a search's result to screen readers in a live region already on the page", async () => {
    renderPage();
    await screen.findByTestId("global-task-t-working");
    // The region must exist before the change, or screen readers miss it.
    const status = screen.getByTestId("global-tasks-status");
    expect(status).toHaveAttribute("role", "status");
    expect(status).toHaveAttribute("aria-live", "polite");
    expect(status).toHaveTextContent("");
    const search = screen.getByTestId("global-tasks-search");

    await userEvent.type(search, "LAUNCH");
    expect(screen.getByTestId("global-tasks-status")).toBe(status);
    expect(status).toHaveTextContent("1 task matches.");
    expect(within(status).getByText("1 task matches.")).toHaveClass("sr-only");

    await userEvent.type(search, " zzz");
    expect(within(status).getByTestId("global-tasks-empty")).toHaveTextContent(
      "No tasks match your search.",
    );
    expect(search).toHaveFocus();

    await userEvent.clear(search);
    expect(await screen.findByTestId("global-task-t-asked")).toBeInTheDocument();
    expect(status).toHaveTextContent("");
  });

  it("shows a stalled task that is also waiting on you as its question alone", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          task({
            id: "t-both",
            title: "Pick the venue",
            needs_you: true,
            stuck: true,
            stuck_reason: "its hand-off never started",
            ask: { reason: "question", question: "Which venue?", options: [], responders: [] },
          }),
        ],
      },
    });
    const row = await screen.findByTestId("global-task-t-both");
    expect(within(row).getByRole("img", { name: "Needs you" })).toBeInTheDocument();
    expect(within(row).queryByTestId("task-row-stuck-t-both")).toBeNull();
    expect(within(row).getByTestId("task-row-question-t-both")).toHaveTextContent(
      /^Which venue\?$/,
    );
  });

  it("lists each stalled task under Needs you with its cause's question and answers", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          ...listing.data,
          task({ id: "t-r1", number: 7, title: "Index the archive", stuck: true }),
          task({ id: "t-r2", number: 8, title: "Rebuild search", stuck: true }),
        ],
        recovery_asks: [
          {
            id: "r-1",
            question: "It hasn't picked up new work in 5h. Restart it?",
            options: [
              { id: "restart_agent", label: "Restart" },
              { id: "leave", label: "Leave it" },
            ],
            ticket_ids: [
              { project_id: "p-launch", ticket_id: "t-r1" },
              { project_id: "p-launch", ticket_id: "t-r2" },
            ],
            raised_at: now - 60,
            cause: { kind: "receiver_down", agent: "Builder" },
          },
        ],
      },
    });
    const needsYou = await screen.findByTestId("global-tasks-needs-you");
    // Each stalled task is its own row, counted with the question already asked.
    expect(within(needsYou).getByRole("heading")).toHaveTextContent(/^Needs you3$/);
    for (const id of ["t-r1", "t-r2"]) {
      const row = within(needsYou).getByTestId(`global-task-${id}`);
      expect(within(row).getByTestId(`task-row-question-${id}`)).toHaveTextContent(
        /^It hasn't picked up new work in 5h\. Restart it\?$/,
      );
      expect(within(row).getByRole("img", { name: "Needs you" })).toBeInTheDocument();
      // The answers wait behind the row's Reply.
      // oxlint-disable-next-line no-await-in-loop -- each row's Reply is opened one at a time.
      await userEvent.click(within(row).getByTestId(`task-row-reply-${id}`));
      expect(within(row).getByRole("button", { name: "Restart" })).toBeInTheDocument();
    }
    expect(screen.queryByTestId("global-tasks-group-stuck")).toBeNull();
    expect(screen.getByTestId("global-tasks-list")).not.toHaveTextContent(/Stuck/);
  });

  it("shows a task its agent can't start once under Needs you, with its answers", async () => {
    renderPage({
      list: {
        ...listing,
        data: [
          ...listing.data,
          task({
            id: "t-idle",
            number: 9,
            project_id: "p-omni",
            project_name: "Omni",
            title: "Summarize the offsite",
            started: false,
            agent: "Scout",
            agent_id: "p-omni",
          }),
        ],
        recovery_asks: [
          {
            id: "not-started:p-omni",
            question: "Scout isn't running, so 1 task can't start.",
            options: [
              { id: "start", label: "Start it now" },
              { id: "cancel", label: "Cancel the task" },
            ],
            ticket_ids: [{ project_id: "p-omni", ticket_id: "t-idle" }],
            raised_at: now - 100,
            cause: { kind: "not_started", agent: "Scout", agent_id: "p-omni", host: null },
          },
        ],
      },
    });
    const needsYou = await screen.findByTestId("global-tasks-needs-you");
    const row = within(needsYou).getByTestId("global-task-t-idle");
    expect(screen.getAllByTestId("global-task-t-idle")).toHaveLength(1);
    expect(screen.queryByRole("heading", { name: /^Not started/ })).toBeNull();
    expect(within(row).getByTestId("task-row-question-t-idle")).toHaveTextContent(
      /^Scout isn't running, so 1 task can't start\.$/,
    );
    await userEvent.click(within(row).getByTestId("task-row-reply-t-idle"));
    expect(within(row).getByRole("button", { name: "Start it now" })).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Cancel the task" })).toBeInTheDocument();
  });

  it("assigns to Omni by default, filing it as one of Omni's tasks", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    expect(within(dialog).getByTestId("new-task-assign").textContent).toContain("Omni");
    expect(within(dialog).queryByText(/Agents arrive soon/)).toBeNull();
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Plan the offsite");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) => path === "/v1/omni-agents/p-omni/tasks" && init?.method === "POST",
        ),
      ).toBe(true),
    );
  });

  it("shows each agent's owner and Managers in the picker, and no results", async () => {
    const releaseDesk = {
      id: "p-release",
      name: "Release desk",
      can_file: true,
      description: "Ships releases",
      builtin: null,
    };
    renderPage({
      list: { ...listing, agents: [...(listing.agents ?? []), releaseDesk] },
      omniAgents: [
        {
          id: "a-release",
          project_id: "p-release",
          name: "Release desk",
          builtin: null,
          owner: "alice.smith@example.com",
          managers: ["owner@example.com"],
        },
      ],
    });
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    expect(await screen.findByTestId("new-task-agent-entry-p-release")).toHaveTextContent(
      /^Alice Smith · Managers: you$/,
    );
    // An agent missing from the agents list (here Omni) just shows no entry.
    expect(screen.queryByTestId("new-task-agent-entry-p-omni")).toBeNull();
  });

  it("names the empty target date field, but keeps a half-typed date visible", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    const field = within(dialog).getByLabelText("Target date");
    expect(within(dialog).getByText("Target date")).toBeTruthy();
    expect(field.className).toContain("text-transparent");
    // jsdom has no partial date entry; the browser reports one as badInput with an empty value.
    Object.defineProperty(field, "validity", { value: { badInput: true }, configurable: true });
    fireEvent.blur(field);
    expect(within(dialog).queryByText("Target date")).toBeNull();
    expect(field.className).not.toContain("text-transparent");
  });

  it("files a new task on a project found by search, with its target date", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Ship the docs");
    await userEvent.click(within(dialog).getByTestId("new-task-priority"));
    // Both lists open over the form, so a phone keeps them solid rather than glass.
    expect(screen.getByRole("listbox")).not.toHaveClass("mobile-menu-glass");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    const picker = await screen.findByTestId("new-task-assign-options");
    expect(picker.closest(".mobile-menu-glass")).toBeNull();
    expect(within(picker).getByText("Agents")).toBeTruthy();
    expect(within(picker).getByText("Projects")).toBeTruthy();
    // Omni is offered once, as an agent, not again as a project.
    expect(within(picker).getAllByText("Omni")).toHaveLength(1);
    await userEvent.type(screen.getByLabelText("Search agents and projects"), "doc");
    expect(within(picker).queryByText("Launch")).toBeNull();
    expect(within(picker).queryByText("Omni")).toBeNull();
    await userEvent.click(within(picker).getByText("Docs"));
    expect(within(dialog).getByTestId("new-task-assign").textContent).toContain("Docs");
    fireEvent.change(within(dialog).getByLabelText("Target date"), {
      target: { value: "2027-01-15" },
    });
    await userEvent.type(within(dialog).getByLabelText("What done looks like"), "Docs live");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([path, init]) => path === "/v1/projects/p-docs/tickets" && init?.method === "POST",
      );
      expect(call).toBeTruthy();
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        title: "Ship the docs",
        description: "Docs live",
        labels: [{ key: "target-date", value: "2027-01-15" }],
      });
    });
  });

  it("offers every agent and project the sidebar lists, then turns on the one picked", async () => {
    renderPage({
      omniAgents: [
        { id: "p-omni", project_id: "p-omni", name: "Omni", builtin: "omni", access: "owner" },
        { id: "a-kv", project_id: "p-kv", name: "Kv agent", builtin: null, access: "owner" },
        {
          id: "a-theirs",
          project_id: "p-theirs",
          name: "Their agent",
          builtin: null,
          access: "viewer",
          shared: true,
        },
      ],
      sidebarProjects: [
        { id: "p-auto", name: "Automation", factory_enabled: false },
        { id: "p-launch", name: "Launch", factory_enabled: true },
        { id: "p-kv", name: "Kv agent", omni_agent_id: "p-kv" },
      ],
    });
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Rotate the keys");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    const picker = await screen.findByTestId("new-task-assign-options");
    const [agentsGroup, projectsGroup] = within(picker).getAllByRole("group");
    await waitFor(() => expect(within(agentsGroup).queryByText("Kv agent")).toBeTruthy());
    const names = (group: HTMLElement) =>
      within(group)
        .getAllByRole("option")
        .map((option) => option.textContent);
    expect(names(agentsGroup)).toEqual(
      ["Omni", "Kv agent"].map((name) => expect.stringContaining(name)),
    );
    // The sidebar's order, then a shared board the caller can file on.
    expect(names(projectsGroup)).toEqual(["Automation", "Launch", "Docs"]);
    expect(within(picker).queryByText("Their agent")).toBeNull();
    await userEvent.click(within(agentsGroup).getByText("Kv agent"));
    expect(within(dialog).getByTestId("new-task-turns-on")).toHaveTextContent(
      "Creating this turns on Kv agent",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const paths = fetchMock.mock.calls
        .filter(([, init]) => init?.method === "POST")
        .map(([path]) => path);
      expect(paths).toEqual(["/v1/omni-agents/a-kv/activate", "/v1/omni-agents/a-kv/tasks"]);
    });
  });

  it("turns on Factory for a plain project before filing on it", async () => {
    renderPage({
      sidebarProjects: [{ id: "p-auto", name: "Automation", factory_enabled: false }],
    });
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Tidy the runbook");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    await userEvent.click(
      await within(await screen.findByTestId("new-task-assign-options")).findByText("Automation"),
    );
    expect(within(dialog).getByTestId("new-task-turns-on")).toHaveTextContent(
      "Creating this turns on Factory for Automation",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const writes = fetchMock.mock.calls
        .filter(([, init]) => init?.method === "PUT" || init?.method === "POST")
        .map(([path, init]) => `${init?.method} ${path}`);
      expect(writes).toEqual([
        "PUT /v1/projects/p-auto/factory",
        "POST /v1/projects/p-auto/tickets",
      ]);
    });
  });

  it("confirms a new task and shows it first in its group, lit up", async () => {
    let filed = false;
    const created = task({
      id: "t-new",
      number: 9,
      project_id: "p-omni",
      project_name: "Omni",
      title: "Plan the offsite",
      agent: "Omni",
      agent_id: "p-omni",
      created_at: now,
    });
    renderPage({
      list: () => (filed ? { ...listing, data: [...listing.data, created] } : listing),
    });
    fetchMock.mockImplementation(
      ((inner) => async (path: Parameters<typeof authenticatedFetch>[0], init?: RequestInit) => {
        if (String(path) === "/v1/omni-agents/p-omni/tasks" && init?.method === "POST") {
          filed = true;
          return respond({ id: "t-new", number: 9, title: "Plan the offsite" });
        }
        return inner(path, init);
      })(fetchMock.getMockImplementation()!) as typeof authenticatedFetch,
    );
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Plan the offsite");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    expect((await screen.findAllByText("Task sent to Omni")).length).toBeGreaterThan(0);
    const row = await screen.findByTestId("global-task-t-new");
    expect(row).toHaveAttribute("data-lit", "true");
    const group = screen.getByTestId("global-tasks-group-in-progress");
    expect(within(group).getAllByTestId(/^global-task-/)[0]).toBe(row);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/c/c-omni-task"));
  });

  it("files nothing when turning the board on fails, and says why in the dialog", async () => {
    renderPage({
      sidebarProjects: [{ id: "p-auto", name: "Automation", factory_enabled: false }],
    });
    const inner = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((async (
      path: Parameters<typeof authenticatedFetch>[0],
      init?: RequestInit,
    ) => {
      if (String(path) === "/v1/projects/p-auto/factory")
        return new Response(
          JSON.stringify({
            error: { code: "forbidden", message: "Factory is off on this server" },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      return inner(path, init);
    }) as typeof authenticatedFetch);
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Tidy the runbook");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    await userEvent.click(
      await within(await screen.findByTestId("new-task-assign-options")).findByText("Automation"),
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    expect(await within(dialog).findByRole("alert")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/tickets"))).toBe(false);
    expect(screen.getByTestId("new-task-dialog")).toBeTruthy();
  });

  it("says a failed load in plain words, and Retry loads the list", async () => {
    let fail = true;
    renderPage({
      list: () => {
        if (fail) throw new Error("500 Internal Server Error");
        return listing;
      },
    });
    const error = await screen.findByTestId("global-tasks-load-error");
    expect(error).toHaveTextContent(
      "Couldn't load your tasks. Check your connection and try again.",
    );
    expect(error.textContent).not.toContain("500");
    fail = false;
    await userEvent.click(within(error).getByRole("button", { name: "Retry" }));
    expect(await screen.findByTestId("global-tasks-needs-you")).toBeTruthy();
    expect(screen.queryByTestId("global-tasks-load-error")).toBeNull();
  });

  it("shortens Show's long choice on a phone so the toolbar keeps one row", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-show"));
    await userEvent.click(
      await screen.findByRole("menuitemradio", { name: "Everything I can see" }),
    );
    const show = screen.getByTestId("global-tasks-show");
    expect(within(show).getByText("Everything I can see")).toHaveClass("max-md:hidden");
    expect(within(show).getByText("All")).toHaveClass("md:hidden");
  });

  it("files a task set Urgent in the modal with that priority", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Checkout is down");
    await userEvent.click(within(dialog).getByTestId("new-task-assign"));
    await userEvent.click(
      within(await screen.findByTestId("new-task-assign-options")).getByText("Docs"),
    );
    await userEvent.click(within(dialog).getByLabelText("Priority"));
    await userEvent.click(await screen.findByRole("option", { name: "Urgent" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([path, init]) => path === "/v1/projects/p-docs/tickets" && init?.method === "POST",
      );
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        title: "Checkout is down",
        description: "",
        labels: [],
        // Tickets take a priority level; 1 is Urgent.
        priority: 1,
      });
    });
  });

  it("sorts each group Urgent, High, Medium, Low, then none, marking Urgent red", async () => {
    const ranked = (["none", "low", "urgent", "medium", "high"] as const).flatMap((priority) => [
      task({ id: `work-${priority}`, title: `Work ${priority}`, priority }),
      task({
        id: `ask-${priority}`,
        title: `Ask ${priority}`,
        priority,
        needs_you: true,
        ask: { reason: "question", question: `Question ${priority}?` },
      }),
    ]);
    fetchMock.mockImplementation(async () => respond({ ...listing, data: ranked }));
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter initialEntries={["/tasks"]}>
          <GlobalTasksPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const order = ["urgent", "high", "medium", "low", "none"];
    const needs = await screen.findByTestId("global-tasks-needs-you");
    const rows = (root: HTMLElement, prefix: string) =>
      [...root.querySelectorAll<HTMLElement>(`[data-testid^="global-task-${prefix}-"]`)].map(
        (row) => row.dataset.testid?.replace(`global-task-${prefix}-`, ""),
      );
    expect(rows(needs, "ask")).toEqual(order);
    expect(rows(document.body, "work")).toEqual(order);
    const marks = screen.getAllByTestId("urgent-mark");
    expect(marks).toHaveLength(2);
    expect(within(screen.getByTestId("global-task-ask-urgent")).getByTestId("urgent-mark")).toBe(
      marks[0],
    );
    expect(within(screen.getByTestId("global-task-work-high")).queryByTestId("urgent-mark")).toBe(
      null,
    );
  });
});
