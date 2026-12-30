import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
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
  taskChat = "c-omni",
  omniAgents,
  sidebarProjects,
}: {
  list?: GlobalTaskList | (() => GlobalTaskList);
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
        <DetailShown conversationId="c-omni" />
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
    expect(within(done).getByText("Done this week")).toBeTruthy();
    // One done and one canceled: the canceled one is listed but not counted as done.
    expect(within(done).getByText("1")).toBeTruthy();
    expect(within(done).queryByText("Old cleanup")).toBeNull();
    fireEvent.click(within(done).getByRole("button", { name: /Done this week/ }));
    expect(within(done).getByText("Old cleanup")).toBeTruthy();
    expect(within(done).getByText("Canceled")).toBeTruthy();
    expect(fetchMock.mock.calls.map(([path]) => path)).toContain(
      "/v1/factory/tasks?show=mine&done_days=7",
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
    expect(within(paused).getByTestId("task-row-paused-t-paused")).toHaveTextContent(
      "Paused · budget",
    );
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
    expect(headings).toEqual(["Needs you", "Launch", "No project (agent tasks)"]);
    expect(within(list).queryByText("In progress")).toBeNull();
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
    expect(await screen.findByTestId("task-row-subtitle-t-waiting")).toHaveTextContent(
      /^Handed to Builder · waiting to start · /,
    );
    expect(screen.queryByTestId("task-row-stuck-t-waiting")).toBeNull();
    expect(screen.queryByTestId("task-row-stuck-t-stalled")).toBeNull();
    expect(screen.getByTestId("global-task-t-stalled")).not.toHaveTextContent(/Stuck/);
    // The hand-off is the row's one gray line.
    expect(screen.getByTestId("task-row-subtitle-t-stalled")).toHaveTextContent(
      /^Handed to Builder · waiting to start · /,
    );
    expect(screen.getByTestId("task-row-subtitle-t-stalled")).not.toHaveTextContent(
      "hasn't started it after 6 min",
    );
  });

  it("lists a task nobody has picked up under Not started, never as in progress", async () => {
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
        ],
      },
    });
    const waiting = await screen.findByTestId("global-task-t-waiting");
    expect(screen.getByRole("heading", { name: /^Not started/ })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /^In progress/ })).toBeNull();
    expect(within(waiting).getByTestId("task-row-state-t-waiting")).toHaveTextContent(
      /^Not started$/,
    );
    expect(waiting).not.toHaveTextContent("In progress");
    // Grouped by project, its pill still says so.
    const user = userEvent.setup();
    await user.click(screen.getByTestId("global-tasks-display"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Project" }));
    expect(
      within(screen.getByTestId("global-task-t-waiting")).getByTestId("task-row-state-t-waiting"),
    ).toHaveTextContent(/^Not started$/);
  });

  it("gives every row its title on two lines, then its agent and date on the gray line", async () => {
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
            updated_at: Date.UTC(2026, 11, 28, 12) / 1000,
          }),
        ],
      },
    });
    const dated = await screen.findByTestId("global-task-t-dated");
    // The title wraps to two lines in a narrow list and keeps one truncated line in a wide one.
    expect(within(dated).getByTestId("task-row-title-t-dated")).toHaveClass(
      "line-clamp-2",
      "@2xl:truncate",
    );
    expect(within(dated).getByTestId("task-row-title-t-dated")).toHaveClass("font-semibold");
    // One gray line under the title, at every width, names who has it and when.
    const datedMeta = within(dated).getByTestId("task-row-subtitle-t-dated");
    expect(datedMeta).toHaveClass("text-muted-foreground/80");
    expect(datedMeta).toHaveTextContent("Launch");
    expect(datedMeta).toHaveTextContent(
      new Date("2026-12-31T00:00:00").toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      }),
    );
    // Without a target date the row still shows a date: when it last moved.
    const undatedMeta = screen.getByTestId("task-row-subtitle-t-undated");
    expect(undatedMeta).toHaveTextContent("Omni");
    expect(undatedMeta).toHaveTextContent(
      new Date(Date.UTC(2026, 11, 28, 12)).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      }),
    );
  });

  it("puts every flag in a pill on the title line, and none says Stuck", async () => {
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
    const flags = await screen.findByTestId("task-row-flags-t-stalled");
    // The flags sit beside the title, whatever the row has.
    for (const id of ["t-stalled", "t-stuck", "t-late"]) {
      const rowFlags = screen.getByTestId(`task-row-flags-${id}`);
      expect(rowFlags).toHaveClass("contents");
      expect(rowFlags).not.toHaveClass("basis-full");
      expect(rowFlags.parentElement).toContainElement(screen.getByTestId(`task-row-title-${id}`));
    }
    const pill = screen.getByTestId("task-row-overdue-t-stalled");
    expect(flags).toContainElement(pill);
    // Muted pills: pink is only for what waits on the viewer.
    expect(pill).toHaveClass("rounded-full", "bg-muted", "text-muted-foreground");
    expect(screen.getByTestId("global-tasks-list")).not.toHaveTextContent(/Stuck/);
    // Who it went to is on the gray line, not a flag.
    expect(flags).not.toContainElement(screen.getByTestId("task-row-subtitle-t-stalled"));
    // A long line is cut short; its tooltip has the whole of it.
    const line = screen.getByTestId("task-row-subtitle-t-stalled").querySelector("span");
    expect(line).toHaveClass("line-clamp-2", "@2xl:truncate");
    expect(line).toHaveAttribute("title", expect.stringMatching(/^Handed to Builder · waiting/));
  });

  it("gives the list a page of reading width", async () => {
    renderPage();
    const list = await screen.findByTestId("global-tasks-list");
    expect(list.parentElement).toHaveClass("max-w-4xl");
    expect(list.parentElement).not.toHaveClass("max-w-6xl");
  });

  it("names a long agent in full on the gray line, cut short only in a wide list", async () => {
    const long = "Growth Marketing Manager for Launches";
    renderPage({
      list: { ...listing, data: [task({ id: "t-long", agent: long, agent_id: "a-1" })] },
    });
    const line = await screen.findByTestId("task-row-subtitle-t-long");
    expect(line).toHaveTextContent(long);
    expect(within(line).getByText(new RegExp(long))).toHaveClass("line-clamp-2", "@2xl:truncate");
  });

  it("shows the target date, else when the task last moved, on the gray line", async () => {
    const short = (date: Date) =>
      date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const updated_at = Date.UTC(2026, 10, 18, 12) / 1000;
    renderPage({
      list: {
        ...listing,
        data: [
          task({ id: "t-dated", target_date: "2099-12-31", updated_at }),
          task({ id: "t-undated", number: 2, updated_at }),
          task({ id: "t-late", number: 3, target_date: "2020-01-02", updated_at }),
        ],
      },
    });
    const dated = await screen.findByTestId("task-row-subtitle-t-dated");
    expect(dated.textContent).toBe(`Launch · ${short(new Date("2099-12-31T00:00:00"))}`);
    const undated = screen.getByTestId("task-row-subtitle-t-undated");
    expect(undated.textContent).toBe(`Launch · ${short(new Date(updated_at * 1000))}`);
    expect(undated).toHaveClass("text-muted-foreground/80");
    const late = screen.getByTestId("task-row-subtitle-t-late");
    expect(late.textContent).toBe(`Launch · ${short(new Date("2020-01-02T00:00:00"))}`);
    // A passed target date is flagged with a pill, not by coloring the date.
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
    await user.click(within(done).getByRole("button", { name: /Done this week/ }));
    expect(await unassigned()).toBe("Unassigned4");
    await user.click(within(done).getByRole("button", { name: /Done this week/ }));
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
    expect(within(needs).getByText("Waiting on you · approve git checkout")).toBeInTheDocument();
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
    const wait = within(row).getByText("Waiting on you · approve update ticket");
    expect(wait.className).not.toContain("truncate");
    expect(row).not.toHaveTextContent("mcp__");
    for (const name of ["Approve", "Deny"]) {
      expect(within(row).getByRole("button", { name })).toHaveClass("mobile-touch-target");
    }
  });

  it("denies a native harness's prompt with the delivery attempt its card would send", async () => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue(
      snapshot([gitCheckoutPrompt({ native_delivery: { state: "ready", attempt: "att-1" } })]),
    );
    renderPage({ list: { ...listing, data: [gatedTask()] } });
    const row = await screen.findByTestId("global-task-t-gated");
    await userEvent.click(await within(row).findByRole("button", { name: "Deny" }));
    expect(sessionsApi.approve).toHaveBeenCalledWith("c-worker", "elicit_1", {
      action: "decline",
      _meta: { native_delivery_attempt: "att-1" },
    });
    // Until the harness takes it, the row says so instead of offering the buttons again.
    expect(await within(row).findByText("Denying…")).toBeInTheDocument();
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
    await waitFor(() =>
      expect(screen.getByTestId("answer-t-gated")).toHaveAttribute("data-prompt-read"),
    );
    // Nothing on the ticket to approve or reply to, and the question needs its own card.
    expect(within(needs).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(needs).queryByRole("button", { name: "Reply" })).toBeNull();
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
    expect(within(row).getByText("Waiting on you · approve git push")).toBeInTheDocument();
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

  it("offers no approve or deny for an agent task's prompt that asks for more", async () => {
    renderPage({ list: { ...listing, data: [agentGatedTask({ yes_no: false })] } });
    const row = await screen.findByTestId("global-task-t-gated");
    expect(within(row).getByText("Needs more than approve or deny")).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Deny" })).toBeNull();
  });

  it("offers only the answer an unconfirmed delivery must repeat", async () => {
    renderPage({
      list: { ...listing, data: [agentGatedTask({ native_delivery_action: "accept" })] },
    });
    const row = await screen.findByTestId("global-task-t-gated");
    expect(within(row).getByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Deny" })).toBeNull();
  });

  it.each([
    ["a newer prompt than the one the row names", snapshot([gitCheckoutPrompt({}, "elicit_2")])],
    ["a session the viewer can only read", snapshot([gitCheckoutPrompt()], 1)],
  ])("only opens the session for %s", async (_case, waiting) => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue(waiting);
    renderPage({ list: { ...listing, data: [gatedTask()] } });
    const answer = await screen.findByTestId("answer-t-gated");
    await waitFor(() => expect(answer).toHaveAttribute("data-prompt-read"));
    expect(within(answer).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(answer).queryByRole("button", { name: "Deny" })).toBeNull();
    expect(within(answer).getByRole("button", { name: "Review" })).toBeInTheDocument();
    expect(sessionsApi.approve).not.toHaveBeenCalled();
  });

  it("shows an agent's own task with no project, and flags a passed target date", async () => {
    renderPage();
    const omni = await screen.findByTestId("global-task-t-omni");
    expect(within(omni).getByTestId("task-row-subtitle-t-omni")).toHaveTextContent(/^Omni · /);
    expect(omni).not.toHaveTextContent("Launch");
    const late = screen.getByTestId("global-task-t-late");
    expect(within(late).getByText("Overdue")).toBeTruthy();
    expect(within(late).getByTestId("task-row-subtitle-t-late")).toHaveTextContent(/^Reviewer · /);
    expect(within(omni).queryByText("Overdue")).toBeNull();
  });

  it("opens an agent's task in your chat about it, focused on the task", async () => {
    renderPage();
    fireEvent.click(await screen.findByTestId("global-task-t-omni"));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/c/c-omni"));
    expect(getFocusedTask("c-omni")).toEqual({
      projectId: "p-omni",
      ticketId: "t-omni",
      number: 5,
      title: "Answer the release question",
    });
    expect(screen.getByTestId("detail-shown").textContent).toBe("true");
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBe("c-omni");
    expect(fetchMock.mock.calls.some(([path]) => String(path).includes("/projects/p-omni"))).toBe(
      false,
    );
  });

  it("starts your chat about an agent's task on its first open", async () => {
    renderPage({ taskChat: null });
    fireEvent.click(await screen.findByTestId("global-task-t-omni"));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe(
        "/?project=Omni&agent=p-omni&task-chat=t-omni",
      ),
    );
    expect(getFocusedTask("c-omni")).toBeNull();
  });

  it("keeps an agent's task on its board when you can't chat with the agent", async () => {
    renderPage({ taskChat: "forbidden" });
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
    expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/chat"))).toBe(false);
  });

  it("flags a task held back by its agent's monthly limit", async () => {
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
    expect(within(paused).getByText("Paused · budget")).toBeTruthy();
    // The flag sits beside a long title; it stays on one line rather than wrapping.
    expect(screen.getByTestId("task-row-paused-t-paused")).toHaveClass(
      "shrink-0",
      "whitespace-nowrap",
    );
    expect(
      within(screen.getByTestId("global-task-t-going")).queryByText("Paused · budget"),
    ).toBeNull();
  });

  it("puts the answer inside the row, under its question", async () => {
    renderPage();
    const row = await screen.findByTestId("global-task-t-asked");
    const answer = within(row).getByTestId("answer-t-asked");
    expect(answer.parentElement).toBe(row);
  });

  it("leaves a long question's answers to the task: Reply opens it", async () => {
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
    // A choice too long for a button leaves only Reply, under the row's text.
    const answer = within(row).getByTestId("answer-t-long");
    expect(
      within(answer)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Reply"]);
    expect(row.lastElementChild).toBe(answer);
    await userEvent.click(within(answer).getByRole("button", { name: "Reply" }));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/projects/p-launch/T-1"),
    );
    expect(screen.queryByRole("textbox", { name: `Reply to ${title}` })).toBeNull();
  });

  it("lists up to two short choices, the first in pink, and more leave only Reply", async () => {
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
    const two = within(await screen.findByTestId("answer-t-two"));
    expect(two.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Red",
      "Green",
      "Reply",
    ]);
    const red = two.getByRole("button", { name: "Red" });
    expect(red).toHaveClass("bg-pink-600", "text-white");
    expect(two.getByRole("button", { name: "Green" })).not.toHaveClass("bg-pink-600");
    // A choice still wraps rather than running past the list.
    expect(red).toHaveClass("whitespace-normal", "max-w-full", "h-auto");

    const three = within(screen.getByTestId("answer-t-three"));
    expect(three.getAllByRole("button").map((button) => button.textContent)).toEqual(["Reply"]);
    await userEvent.click(three.getByRole("button", { name: "Reply" }));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/projects/p-launch/T-2"),
    );
  });

  it("puts the answer below the row's text, where Reply opens a box in place", async () => {
    renderPage();
    const row = await screen.findByTestId("global-task-t-asked");
    const answer = within(row).getByTestId("answer-t-asked");
    expect(row).toHaveClass("flex-col");
    expect(row.lastElementChild).toBe(answer);
    expect(answer).not.toHaveClass("max-w-[60%]");
    await userEvent.click(within(row).getByRole("button", { name: "Reply" }));
    expect(within(answer).getByLabelText("Reply to Pick the export format")).toBeInTheDocument();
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
    expect(within(row).getByTestId("task-row-state-t-both")).toHaveTextContent("Waiting on you");
    expect(within(row).queryByTestId("task-row-stuck-t-both")).toBeNull();
    expect(within(row).getByTestId("task-row-subtitle-t-both")).toHaveTextContent(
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
      expect(within(row).getByTestId(`task-row-subtitle-${id}`)).toHaveTextContent(
        /^It hasn't picked up new work in 5h\. Restart it\?$/,
      );
      expect(within(row).getByTestId(`task-row-state-${id}`)).toHaveTextContent("Waiting on you");
      expect(within(row).getByRole("button", { name: "Restart" })).toBeInTheDocument();
    }
    expect(screen.queryByTestId("global-tasks-group-stuck")).toBeNull();
    expect(screen.getByTestId("global-tasks-list")).not.toHaveTextContent(/Stuck/);
  });

  it("assigns to Omni by default, filing on its board", async () => {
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
          ([path, init]) => path === "/v1/projects/p-omni/tickets" && init?.method === "POST",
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
    const field = within(dialog).getByLabelText("Target date (optional)");
    expect(within(dialog).getByText("Target date (optional)")).toBeTruthy();
    expect(field.className).toContain("text-transparent");
    // jsdom has no partial date entry; the browser reports one as badInput with an empty value.
    Object.defineProperty(field, "validity", { value: { badInput: true }, configurable: true });
    fireEvent.blur(field);
    expect(within(dialog).queryByText("Target date (optional)")).toBeNull();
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
    fireEvent.change(within(dialog).getByLabelText("Target date (optional)"), {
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
      expect(paths).toEqual(["/v1/omni-agents/a-kv/activate", "/v1/projects/p-kv/tickets"]);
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
        if (String(path) === "/v1/projects/p-omni/tickets" && init?.method === "POST") {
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
    expect(within(group).getAllByRole("button")[0]).toBe(row);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/c/c-omni"));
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
        priority: "urgent",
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
