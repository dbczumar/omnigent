// A task's progress card: New, part way and Done, and what it offers in an agent's chat.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConversationScopeContext } from "@/components/chat/conversationScope";
import type * as FactoryApiModule from "@/lib/factoryApi";
import type * as GlobalTasksApi from "@/lib/globalTasksApi";
import { replyToTask } from "@/lib/globalTasksApi";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import type { TaskProgressCard as Card } from "@/lib/taskNotice";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import { listTicketAttachments } from "@/lib/factoryApi";
import { TaskProgressCard, taskProgressStatus } from "./TaskProgressCard";

// The reply's write to the ticket is the Tasks row's own, tested with it; here only that the
// card hands it the asking ticket matters.
vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof GlobalTasksApi>()),
  replyToTask: vi.fn(async () => ({})),
}));
// The take names a file the task produced; its link comes from the task's attachments.
vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApiModule>()),
  listTicketAttachments: vi.fn(),
}));

const CHAT = "agent-chat-7";

const NEW: Card = {
  ticketId: "ticket_9",
  number: 9,
  title: "Ship the export",
  state: "new",
  done: 0,
  total: 2,
  finished: [],
  planned: ["Merge the fix", "Tag the release"],
  take: "",
  next: "Merge the fix",
  questions: 0,
  postedAt: null,
};
const PART: Card = {
  ...NEW,
  state: "progress",
  done: 1,
  finished: ["Merge the fix"],
  planned: [],
  take: "Merged; the export is faster.",
  next: "Tag the release",
  questions: 2,
};
const DONE: Card = { ...PART, state: "done", done: 2, finished: ["Tag the release"], next: null };
const WAITING: Card = {
  ...NEW,
  state: "waiting",
  planned: [],
  next: null,
  questions: 1,
  ask: {
    key: "ticket_10:4",
    ticketId: "ticket_10",
    projectId: "project-1",
    title: "Merge the fix",
    reason: "question",
    question: "Which profile should I use?",
    options: [],
    needsHuman: "Which profile should I use?",
  },
};
const ANSWERED: Card = {
  ...WAITING,
  state: "answered",
  ask: { ...WAITING.ask!, answer: "Use the staging one", answeredByYou: true },
};

afterEach(cleanup);

// Positions a row's links and buttons above the title's phone tap target.
const ROWS_ABOVE_TITLE = "[&_:is(a,button):not(.absolute)]:relative";

function renderCard(
  card: Card,
  { agentChat = true, detail }: { agentChat?: boolean; detail?: string } = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["session", CHAT], {
    projectId: "project-1",
    labels: agentChat ? { [OMNI_AGENT_THREAD_LABEL]: "true" } : {},
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ConversationScopeContext.Provider value={CHAT}>
          <TaskProgressCard card={card} detail={detail} />
        </ConversationScopeContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("taskProgressStatus", () => {
  it("counts the parts, and reads New or Done", () => {
    expect(taskProgressStatus(NEW)).toBe("New · 0 of 2 done");
    expect(taskProgressStatus({ ...NEW, total: 0, planned: [] })).toBe("New");
    expect(taskProgressStatus(PART)).toBe("1 of 2 done");
    expect(taskProgressStatus(DONE)).toBe("Done");
    expect(taskProgressStatus(WAITING)).toBe("Waiting on you");
    expect(taskProgressStatus(ANSWERED)).toBe("Answered");
    expect(taskProgressStatus({ ...WAITING, state: "retired" })).toBe("No longer needed");
  });
});

describe("taskProgressStatus from the task's own state", () => {
  it("doesn't call a planned task new once it's being worked on, and says when it's stuck", () => {
    expect(taskProgressStatus({ ...NEW, taskState: "in_progress" })).toBe("0 of 2 done");
    expect(taskProgressStatus({ ...PART, taskState: "stuck" })).toBe("Stuck · 1 of 2 done");
    expect(taskProgressStatus({ ...DONE, taskState: "done" })).toBe("Done");
  });
});

describe("TaskProgressCard", () => {
  it("leads with what changed, under the title", () => {
    renderCard({ ...NEW, change: "Started: Merge the fix", taskState: "in_progress" });
    expect(screen.getByTestId("task-progress-change").textContent).toBe("Started: Merge the fix");
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· 0 of 2 done");
  });

  it("shows no change line on a card from before cards said one", () => {
    renderCard(NEW);
    expect(screen.queryByTestId("task-progress-change")).toBeNull();
  });

  it("says a task chat's head waits on the person, with its count and plan", () => {
    renderCard({ ...NEW, waitingOnYou: true });
    const status = screen.getByTestId("task-progress-status");
    expect(status.textContent).toBe("· Waiting on you · 0 of 2 done");
    expect(status.className).toContain("text-brand-accent");
    expect(screen.getAllByLabelText("Planned")).toHaveLength(2);
  });

  it("ends a long title with an ellipsis inside the task's link, not by clipping the link", () => {
    renderCard(NEW);
    const title = screen.getByText(NEW.title);
    expect(title.closest("button")).toBeTruthy();
    expect(title.className).toContain("line-clamp-2");
    expect(title.parentElement?.parentElement?.className).not.toContain("truncate");
  });

  it("shows a new task's planned parts and what's next", () => {
    renderCard(NEW);
    const card = screen.getByTestId("task-progress-card");
    expect(card.dataset.state).toBe("new");
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· New · 0 of 2 done");
    expect(screen.getAllByLabelText("Planned")).toHaveLength(2);
    expect(screen.getByText("Tag the release")).toBeTruthy();
    expect(screen.getByText("Next: Merge the fix")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open task" })).toBeTruthy();
    expect(screen.queryByText(/waiting for you/)).toBeNull();
  });

  it("shows what finished, the take, what's next and the waiting questions", () => {
    renderCard(PART);
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· 1 of 2 done");
    expect(screen.getAllByLabelText("Finished")).toHaveLength(1);
    expect(screen.getByTestId("task-progress-take").textContent).toContain("export is faster");
    expect(screen.getByText("Next: Tag the release")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "2 questions are waiting for you" }));
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBe(CHAT);
  });

  it("links a file the take names to the task's attachment, as the result does", async () => {
    const FILE_ID = "c".repeat(32);
    vi.mocked(listTicketAttachments).mockResolvedValue({
      data: [
        {
          event_id: "evt_1",
          position: 0,
          user_id: null,
          session_id: null,
          created_at: 0,
          output: { file_id: FILE_ID, filename: "fe6-r6-one.md" },
          file: { id: FILE_ID, filename: "fe6-r6-one.md", type: "file" },
        },
      ],
      next_cursor: null,
    } as unknown as Awaited<ReturnType<typeof listTicketAttachments>>);
    renderCard({ ...PART, take: "Wrote the summary to `fe6-r6-one.md`." });

    const link = await screen.findByRole("link", { name: "fe6-r6-one.md" });
    expect(link).toHaveAttribute("href", `/v1/projects/project-1/files/${FILE_ID}/content`);
    expect(screen.getByTestId("task-progress-take")).toContainElement(link);
  });

  it("leads a Done card with its result and doesn't say the result again", () => {
    renderCard({
      ...DONE,
      change: "Finished the task",
      take: "notes.md is written and read back.",
    });
    expect(screen.getByTestId("task-progress-change").textContent).toBe(
      "Done: notes.md is written and read back.",
    );
    expect(screen.queryByTestId("task-progress-take")).toBeNull();
    expect(screen.queryByText(/Finished the task/)).toBeNull();
    // The finished step keeps its row with its check.
    expect(screen.getAllByLabelText("Finished")).toHaveLength(1);
  });

  it("keeps a Done card's list result a list under its Done line", () => {
    renderCard({ ...DONE, take: "- a.md written\n- b.md written" });
    const change = screen.getByTestId("task-progress-change");
    expect(change.textContent).toContain("Done:");
    expect(
      within(change)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["a.md written", "b.md written"]);
  });

  it("never leads a Done card with only Finished when it has no result", () => {
    renderCard({ ...DONE, change: "Finished the task", take: "" });
    expect(screen.getByTestId("task-progress-change").textContent).toBe(
      "Done: all 2 steps are finished",
    );
  });

  it("says Done with nothing next", () => {
    renderCard({ ...DONE, questions: 1 });
    expect(screen.getByTestId("task-progress-card").dataset.state).toBe("done");
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· Done");
    expect(screen.queryByText(/^Next:/)).toBeNull();
    expect(screen.getByRole("button", { name: "1 question is waiting for you" })).toBeTruthy();
  });

  it("offers no task to open outside an agent's chat", () => {
    renderCard(PART, { agentChat: false });
    expect(screen.getByText("Ship the export")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Open task" })).toBeNull();
  });

  it("shows the question a sub-task waits on, and answers it on the asking ticket", async () => {
    renderCard(WAITING);
    const status = screen.getByTestId("task-progress-status");
    expect(status.textContent).toBe("· Waiting on you");
    expect(status.className).toContain("text-brand-accent");
    expect(screen.getByTestId("task-progress-asker").textContent).toBe("Merge the fix needs you");
    expect(screen.getByTestId("task-progress-question").textContent).toContain(
      "Which profile should I use?",
    );
    // The Reply is the brand pink the Tasks row's is, not the theme's black primary.
    expect(screen.getByRole("button", { name: "Reply" }).className).toContain("bg-link");
    expect(screen.queryByText(/waiting for you/)).toBeNull();
    expect(screen.getByRole("button", { name: "Open task" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reply" }));
    fireEvent.change(screen.getByLabelText("Reply to Merge the fix"), {
      target: { value: "Use the staging one" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(screen.queryByLabelText("Reply to Merge the fix")).toBeNull());
    expect(vi.mocked(replyToTask)).toHaveBeenCalledWith(
      expect.objectContaining({ id: "ticket_10", project_id: "project-1" }),
      "Use the staging one",
    );
  });

  it("reads Answered with the reply once the question is answered", () => {
    renderCard(ANSWERED);
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· Answered");
    expect(screen.getByTestId("task-progress-answer").textContent).toBe(
      "You answered: “Use the staging one”",
    );
    // A settled question shows the same green check as a finished part: the accent reads as
    // still waiting on the person.
    const check = screen.getByTestId("task-progress-answer").querySelector("svg circle");
    expect(check?.getAttribute("fill")).toBe("var(--status-green)");
    expect(screen.queryByRole("button", { name: "Reply" })).toBeNull();
    expect(screen.getByRole("button", { name: "Open task" })).toBeTruthy();
  });

  it("quotes someone else's reply without saying you wrote it", () => {
    renderCard({ ...ANSWERED, ask: { ...ANSWERED.ask!, answeredByYou: false } });
    expect(screen.getByTestId("task-progress-answer").textContent).toBe(
      "Answered: “Use the staging one”",
    );
  });

  it("reads No longer needed, with no reply, for a question nothing answered", () => {
    renderCard({ ...WAITING, state: "retired" });
    expect(screen.getByTestId("task-progress-status").textContent).toBe("· No longer needed");
    expect(screen.getByTestId("task-progress-answer").textContent).toBe("No longer needed");
    expect(screen.queryByRole("button", { name: "Reply" })).toBeNull();
  });

  it("keeps a Done card's full result a click away", () => {
    renderCard(DONE, { detail: "The export runs **twice as fast** now." });
    expect(screen.queryByTestId("task-progress-detail")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show result" }));
    expect(screen.getByTestId("task-progress-detail").textContent).toContain("twice as fast");
    expect(screen.getByRole("button", { name: "Hide result" })).toBeTruthy();
  });

  it("gives each link on a Done card a 44px phone target and keeps the desktop's sizes", () => {
    renderCard({ ...DONE, questions: 1 }, { detail: "The export runs **twice as fast** now." });
    const classes = (element: HTMLElement) => element.className.split(/\s+/);
    const result = screen.getByRole("button", { name: "Show result" });
    const question = screen.getByRole("button", { name: "1 question is waiting for you" });
    const open = screen.getByRole("button", { name: "Open task" });
    // The result and question links are 44px boxes of their own on a phone, as Open task is, so
    // no enlarged area reaches over a neighbor.
    for (const link of [result, question]) {
      expect(classes(link)).toEqual(expect.arrayContaining(["max-md:h-11", "max-md:min-w-11"]));
      expect(classes(link)).not.toContain("mobile-hit-area");
    }
    expect(classes(open)).toContain("max-md:h-11");
    // The title's target overlays the rows around it, so the header's layout doesn't change; a
    // link or button in the result leading the card is positioned, so it stays above that target.
    const title = screen.getByRole("button", { name: DONE.title });
    expect(classes(title)).toEqual(expect.arrayContaining(["relative", "mobile-hit-area"]));
    expect(classes(screen.getByTestId("task-progress-change"))).toContain(ROWS_ABOVE_TITLE);
    // Desktop: the links keep their compact text size, with no unprefixed height or width.
    for (const link of [result, question]) {
      expect(classes(link)).toEqual(expect.arrayContaining(["h-auto", "p-0"]));
      expect(classes(link)).not.toEqual(
        expect.arrayContaining([expect.stringMatching(/^(h|min-w)-11$/)]),
      );
    }
    // The toggle keeps its name and state once its result shows.
    fireEvent.click(result);
    const hide = screen.getByRole("button", { name: "Hide result" });
    expect(hide).toHaveAttribute("aria-expanded", "true");
    expect(classes(hide)).toContain("max-md:h-11");
  });

  it("keeps the links of a row right under the title above its phone target", () => {
    const classes = (element: HTMLElement) => element.className.split(/\s+/);
    // No asker row: the question comes straight after the title.
    renderCard({ ...WAITING, ask: { ...WAITING.ask!, title: WAITING.title } });
    expect(screen.queryByTestId("task-progress-asker")).toBeNull();
    expect(classes(screen.getByTestId("task-progress-question"))).toContain(ROWS_ABOVE_TITLE);
    cleanup();
    // A card part way through, with no change or finished rows, shows its take next.
    renderCard({ ...PART, finished: [] });
    expect(classes(screen.getByTestId("task-progress-take"))).toContain(ROWS_ABOVE_TITLE);
  });

  it("shows only the question: no address, lead-up, or what it's waiting for", () => {
    renderCard({
      ...WAITING,
      ask: {
        ...WAITING.ask!,
        title: WAITING.title,
        question:
          "@ada@example.com The draft is done. Which sign-off should I add? Waiting: the " +
          "final update. Meanwhile: the draft is ready above.",
      },
    });
    expect(screen.getByTestId("task-progress-question").textContent?.trim()).toBe(
      "Which sign-off should I add?",
    );
    // The header already names the task that asks.
    expect(screen.queryByTestId("task-progress-asker")).toBeNull();
  });

  it("ends its header with when it was posted", () => {
    const at = Math.floor(Date.now() / 1000);
    renderCard({ ...NEW, postedAt: at });
    expect(screen.getByTestId("task-progress-time").textContent).toBe(
      new Date(at * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }),
    );
  });

  it("marks a Done card and its finished parts with the green Done check", () => {
    const { container } = renderCard(DONE);
    // The header's check is hidden: the status after the title already says Done.
    const header = container.querySelector('[data-testid="task-progress-card"] > div > svg');
    expect(header?.getAttribute("aria-hidden")).toBe("true");
    expect(screen.queryByLabelText("Done")).toBeNull();
    expect(screen.getByLabelText("Finished")).toBeTruthy();
    expect(container.innerHTML).toContain("var(--status-green)");
  });

  it("lists two parts with the same title", () => {
    renderCard({ ...NEW, planned: ["Check it", "Check it"] });
    expect(screen.getAllByText("Check it")).toHaveLength(2);
  });
});
