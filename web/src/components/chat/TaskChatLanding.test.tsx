import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { StickToBottom } from "use-stick-to-bottom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { factoryKeys, type Ticket } from "@/lib/factoryApi";
import { taskSubtaskKeys, type Subtask, type TaskSubtasks } from "@/lib/globalTasksApi";
import type { UserMessageBlock } from "@/lib/blocks";
import { OMNI_AGENT_TASK_CHAT_LABEL } from "@/lib/omniAgentsApi";
import { useChatStore } from "@/store/chatStore";

import { taskChatCard } from "./TaskChatLanding";
import { Transcript } from "./Transcript";

const TICKET = { id: "t-1", number: 7, title: "Ship it", completed_at: null } as Ticket;

function subtask(title: string, status: Subtask["status"], extra: Partial<Subtask> = {}): Subtask {
  return {
    project_id: "p-board",
    ticket_id: `sub-${title}`,
    number: null,
    title,
    status,
    target_date: null,
    question: null,
    needs_you: false,
    dropped_by: null,
    hidden: false,
    editable: true,
    updated_at: null,
    ...extra,
  };
}

function subtasks(...data: Subtask[]): TaskSubtasks {
  return { task_id: "t-1", progress: null, data };
}

describe("taskChatCard", () => {
  it("plans a new task's sub-tasks, leaving out dropped and unreadable ones", () => {
    const card = taskChatCard(
      TICKET,
      subtasks(
        subtask("Write it", "not_started"),
        subtask("Gone", "dropped"),
        subtask("", "in_progress", { title: null, hidden: true, needs_you: true }),
      ),
    );
    expect(card).toMatchObject({
      title: "Ship it",
      state: "new",
      done: 0,
      total: 2,
      planned: ["Write it"],
      finished: [],
      next: "Write it",
      questions: 1,
    });
  });

  it("waits on the person while a step or the task itself asks them", () => {
    const plan = subtasks(subtask("Write it", "not_started"), subtask("Test it", "not_started"));
    expect(taskChatCard(TICKET, plan).waitingOnYou).toBe(false);
    const asked = subtasks(
      subtask("Write it", "in_progress", { needs_you: true }),
      subtask("Test it", "not_started"),
    );
    expect(taskChatCard(TICKET, asked)).toMatchObject({ state: "new", waitingOnYou: true });
    const ownAsk = {
      ...TICKET,
      ask: { reason: "question", responders: ["me"], raised_by_user_id: "agent" },
    } as unknown as Ticket;
    expect(taskChatCard(ownAsk, plan, "me").waitingOnYou).toBe(true);
    expect(taskChatCard(ownAsk, plan, "someone-else").waitingOnYou).toBe(false);
    expect(taskChatCard({ ...TICKET, completed_at: 1 }, asked).waitingOnYou).toBe(false);
  });

  it("lists what's finished once work is under way, and nothing next once done", () => {
    const going = subtasks(subtask("Write it", "done"), subtask("Test it", "in_progress"));
    expect(taskChatCard(TICKET, going)).toMatchObject({
      state: "progress",
      done: 1,
      total: 2,
      finished: ["Write it"],
      next: "Test it",
    });
    expect(taskChatCard({ ...TICKET, completed_at: 1 }, going)).toMatchObject({
      state: "done",
      next: null,
    });
  });

  it("shows a step filed on another board without the task it's for", () => {
    const card = taskChatCard(
      TICKET,
      subtasks(
        subtask("Build the CLI on a new branch (for UX test p27 T-1)", "not_started"),
        subtask("Merge it (for Ship T-12)", "not_started"),
      ),
    );
    expect(card.planned).toEqual(["Build the CLI on a new branch", "Merge it"]);
    expect(card.next).toBe("Build the CLI on a new branch");
  });

  it("leads with the task's latest change, and takes its state from the task", () => {
    const planned = subtasks(subtask("Write it", "not_started"), subtask("Test it", "not_started"));
    expect(taskChatCard(TICKET, planned).change).toBe("Planned 2 steps");
    const started = {
      ...subtasks(subtask("Write it", "in_progress"), subtask("Test it", "not_started")),
      progress: { done: 0, total: 2, state: "in_progress" as const },
    };
    expect(taskChatCard(TICKET, started)).toMatchObject({
      change: "Started: Write it",
      taskState: "in_progress",
    });
    const finished = subtasks(subtask("Write it", "done"), subtask("Test it", "not_started"));
    expect(taskChatCard(TICKET, finished).change).toBe("Finished 1 step");
    expect(taskChatCard({ ...TICKET, completed_at: 1 }, finished)).toMatchObject({
      change: "Finished the task",
      taskState: "done",
    });
  });

  it("names the task itself as next before it has sub-tasks", () => {
    expect(taskChatCard(TICKET, undefined)).toMatchObject({ state: "new", next: "Ship it" });
  });
});

describe("a new task chat's landing", () => {
  beforeEach(() => {
    useChatStore.setState({
      conversationId: "c1",
      blocks: [],
      loadedItemIds: [],
      failedInputs: [],
    });
  });
  afterEach(() => {
    cleanup();
    useChatStore.setState({
      blocks: [],
      loadedItemIds: [],
      failedInputs: [],
      conversationId: null,
    });
  });

  function renderTranscript(client: QueryClient) {
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/c/c1"]}>
          <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
            <StickToBottom>
              <Transcript
                setConversationEl={vi.fn()}
                containerEl={null}
                scroller={null}
                setScroller={vi.fn()}
                sendScrollNonce={0}
                hasMoreHistory={false}
                loadingMoreHistory={false}
                isMobileViewport={false}
                showsWorking={false}
                agentsError={null}
                sandboxLaunching={false}
                spacerMeasureRef={{ current: null }}
              />
            </StickToBottom>
          </CapabilitiesProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("shows the task's card instead of the generic landing", () => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(["session", "c1"], {
      id: "c1",
      projectId: "p-board",
      labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "t-1" },
    });
    client.setQueryData(factoryKeys.ticket("p-board", "t-1"), TICKET);
    client.setQueryData(
      taskSubtaskKeys.task("p-board", "t-1"),
      subtasks(subtask("Write it", "not_started"), subtask("Test it", "not_started")),
    );
    renderTranscript(client);
    const card = screen.getByTestId("task-progress-card");
    expect(within(card).getByText("Ship it")).toBeVisible();
    expect(within(card).getByTestId("task-progress-status")).toHaveTextContent("New · 0 of 2 done");
    expect(within(card).getByText("Write it")).toBeVisible();
    expect(within(card).getByText("Next: Write it")).toBeVisible();
    expect(screen.queryByText("What should we work on?")).toBeNull();
  });

  it("keeps the task's card as the chat's head, left-aligned, once notices post", () => {
    const notice: UserMessageBlock = {
      type: "user_message",
      ctx: { agent: null, depth: 0, turn: 0, timestamp: 0, responseId: "n1", itemId: "n1" },
      content: [{ type: "input_text", text: "Started on Write it" }],
    };
    useChatStore.setState({ blocks: [notice] });
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(["session", "c1"], {
      id: "c1",
      projectId: "p-board",
      labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "t-1" },
    });
    client.setQueryData(factoryKeys.ticket("p-board", "t-1"), TICKET);
    client.setQueryData(
      taskSubtaskKeys.task("p-board", "t-1"),
      subtasks(subtask("Write it", "in_progress"), subtask("Test it", "not_started")),
    );
    renderTranscript(client);
    const card = screen.getByTestId("task-progress-card");
    const message = screen.getByText("Started on Write it");
    expect(card.compareDocumentPosition(message) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card).toHaveClass("text-left");
    expect(within(card).getByText("Test it")).toBeVisible();
  });

  it("keeps the generic landing for a chat that isn't about one task", () => {
    const client = new QueryClient();
    client.setQueryData(["session", "c1"], { id: "c1", projectId: "p-board", labels: {} });
    renderTranscript(client);
    expect(screen.getByText("What should we work on?")).toBeVisible();
    expect(screen.queryByTestId("task-progress-card")).toBeNull();
  });
});
