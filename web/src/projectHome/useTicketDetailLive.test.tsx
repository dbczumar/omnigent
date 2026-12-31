import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { type Subtask, taskSubtaskKeys } from "@/lib/globalTasksApi";
import type * as SessionUpdatesSocketModule from "@/lib/sessionUpdatesSocket";
import type { SessionUpdatesFrame } from "@/lib/sessionUpdatesSocket";
import type { TicketWatch } from "@/lib/sharedSessionUpdates";

// The tab's shared socket is a transport, covered by its own tests; these cover the hook.
// Each handle has one listener, which the socket calls once per frame.
interface FakeSet {
  listener: (frame: SessionUpdatesFrame) => void;
  background: boolean;
  tickets: TicketWatch[];
  stopped: boolean;
}
const sets: FakeSet[] = [];
let routed: string | null = null;
vi.mock("@/lib/ticketActivityUpdates", () => ({
  factoryUpdatesRoutedProject: () => routed,
  watchTicketSet: (
    listener: (frame: SessionUpdatesFrame) => void,
    options: { background?: boolean } = {},
  ) => {
    const fake: FakeSet = {
      listener,
      background: options.background === true,
      tickets: [],
      stopped: false,
    };
    sets.push(fake);
    return {
      set: (tickets: TicketWatch[]) => {
        fake.tickets = [...tickets];
      },
      stop: () => {
        fake.stopped = true;
        fake.tickets = [];
      },
    };
  },
}));

// Whether the tab's updates socket is up; the hook only asks.
let socketUp = true;
vi.mock("@/lib/sessionUpdatesSocket", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionUpdatesSocketModule>()),
  factoryUpdatesSocket: { isConnected: () => socketUp },
}));

const {
  OFF_ROUTE_SUBTASK_POLL_MS,
  SOCKET_DOWN_SUBTASK_POLL_MS,
  SUBTASK_REFRESH_DELAY_MS,
  WATCHED_SUBTASK_LIMIT,
  useTicketDetailLive,
} = await import("./useTicketDetailLive");

const SUBTASKS_KEY = taskSubtaskKeys.task("proj", "tick");

function subtask(ticket: string, fields: Partial<Subtask> = {}): Subtask {
  return { project_id: "other", ticket_id: ticket, status: "in_progress", ...fields } as Subtask;
}

function send(frame: SessionUpdatesFrame) {
  for (const fake of sets) if (!fake.stopped) fake.listener(frame);
}

const moved = (ticket: string, position: number, project = "other"): SessionUpdatesFrame => ({
  type: "ticket_activity",
  project_id: project,
  ticket_id: ticket,
  position,
});

let client: QueryClient;
let invalidate: ReturnType<typeof vi.spyOn>;

function mount(subtasks: Subtask[], lastPosition = 3) {
  client.setQueryData(SUBTASKS_KEY, { data: subtasks });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ position }) => useTicketDetailLive("proj", "tick", position, true), {
    wrapper,
    initialProps: { position: lastPosition },
  });
}

const invalidatedKeys = () =>
  invalidate.mock.calls.map(([filters]: unknown[]) => (filters as { queryKey: unknown }).queryKey);

beforeEach(() => {
  vi.useFakeTimers();
  routed = null;
  socketUp = true;
  client = new QueryClient();
  invalidate = vi.spyOn(client, "invalidateQueries");
});

afterEach(() => {
  cleanup();
  sets.length = 0;
  vi.useRealTimers();
});

it("refreshes sub-tasks when the ticket's own position advances", () => {
  const view = mount([]);
  expect(invalidate).not.toHaveBeenCalled();
  view.rerender({ position: 4 });
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
});

it("watches unfinished sub-tasks first, up to the limit, skipping hidden ones and itself", () => {
  const open = Array.from({ length: WATCHED_SUBTASK_LIMIT }, (_, i) => subtask(`s${i}`));
  mount([
    subtask("finished", { status: "done" }),
    subtask("hidden", { hidden: true }),
    subtask("tick", { project_id: "proj" }),
    ...open,
  ]);
  expect(sets).toHaveLength(1);
  // An open ticket's sub-tasks are shown, so they aren't background watches.
  expect(sets[0].background).toBe(false);
  expect(sets[0].tickets.map((ticket) => ticket.ticket_id)).toEqual(open.map((s) => s.ticket_id));
});

it("re-reads sub-tasks when one moves past the position it was watched at", () => {
  mount([subtask("a"), subtask("b")]);
  act(() => {
    send(moved("a", 7));
    send(moved("b", 2));
  });
  act(() => vi.advanceTimersByTime(SUBTASK_REFRESH_DELAY_MS));
  expect(invalidate).not.toHaveBeenCalled();

  act(() => {
    send(moved("a", 8));
    send(moved("b", 3));
  });
  act(() => vi.advanceTimersByTime(SUBTASK_REFRESH_DELAY_MS));
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
});

it("keeps its watch set and a pending refresh when the sub-tasks change", () => {
  mount([subtask("a"), subtask("b")]);
  act(() => {
    send(moved("a", 1));
    send(moved("b", 1));
    send(moved("a", 2));
  });
  act(() => {
    client.setQueryData(SUBTASKS_KEY, { data: [subtask("a"), subtask("c")] });
    // The cache tells its observers on the next tick.
    vi.advanceTimersByTime(0);
  });
  expect(sets).toHaveLength(1);
  expect(sets[0].tickets.map((ticket) => ticket.ticket_id)).toEqual(["a", "c"]);
  act(() => vi.advanceTimersByTime(SUBTASK_REFRESH_DELAY_MS));
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
});

it("on a board's own connection, watches that board's sub-tasks and re-reads the rest", () => {
  routed = "proj";
  mount([subtask("here", { project_id: "proj" }), subtask("away")]);
  expect(sets[0].tickets).toEqual([{ project_id: "proj", ticket_id: "here" }]);
  act(() => vi.advanceTimersByTime(OFF_ROUTE_SUBTASK_POLL_MS));
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
});

it("re-reads sub-tasks while the updates socket is down, and stops once it's back", () => {
  socketUp = false;
  mount([subtask("a")]);
  act(() => vi.advanceTimersByTime(SOCKET_DOWN_SUBTASK_POLL_MS));
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
  socketUp = true;
  act(() => vi.advanceTimersByTime(SOCKET_DOWN_SUBTASK_POLL_MS * 3));
  expect(invalidatedKeys()).toEqual([SUBTASKS_KEY]);
});
