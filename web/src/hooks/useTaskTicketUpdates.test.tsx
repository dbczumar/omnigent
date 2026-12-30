import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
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
vi.mock("@/lib/ticketActivityUpdates", () => ({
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

const { TASK_TICKET_COALESCE_MS, TASK_TICKETS_WATCHED_MAX, openTaskTickets, useTaskTicketUpdates } =
  await import("./useTaskTicketUpdates");

const KEY = ["global-tasks", "mine", 7] as const;

function task(id: string, fields: Partial<GlobalTask> = {}): GlobalTask {
  return { id, project_id: "board", state: "in_progress", ...fields } as GlobalTask;
}

function send(frame: SessionUpdatesFrame) {
  for (const fake of sets) if (!fake.stopped) fake.listener(frame);
}

const moved = (ticket: string, position: number, project = "board"): SessionUpdatesFrame => ({
  type: "ticket_activity",
  project_id: project,
  ticket_id: ticket,
  position,
});

let client: QueryClient;
let invalidate: ReturnType<typeof vi.spyOn>;

function mount(tasks: GlobalTask[]) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ rows }) => useTaskTicketUpdates(KEY, rows), {
    wrapper,
    initialProps: { rows: tasks },
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient();
  invalidate = vi.spyOn(client, "invalidateQueries");
});

afterEach(() => {
  cleanup();
  sets.length = 0;
  vi.useRealTimers();
});

it("watches open tasks before sub-tasks, skipping finished ones and stopping at the cap", () => {
  const many = Array.from({ length: TASK_TICKETS_WATCHED_MAX + 2 }, (_, i) => task(`t${i}`));
  const rows = [
    task("done", { state: "done" }),
    task("parent", {
      sub_tasks: [task("sub", { project_id: "other" }), task("old", { state: "done" })],
    }),
  ];
  expect(openTaskTickets(rows)).toEqual([
    ["board", "parent"],
    ["other", "sub"],
  ]);
  expect(openTaskTickets([...many, ...rows])).toHaveLength(TASK_TICKETS_WATCHED_MAX);
  expect(openTaskTickets([...many, ...rows])).not.toContainEqual(["board", "parent"]);
});

it("re-reads the list once when a watched task moves past the position it was watched at", () => {
  mount([task("a"), task("b", { sub_tasks: [task("s", { project_id: "other" })] })]);
  expect(sets).toHaveLength(1);
  expect(sets[0].background).toBe(true);
  expect(sets[0].tickets).toEqual([
    { project_id: "board", ticket_id: "a" },
    { project_id: "board", ticket_id: "b" },
    { project_id: "other", ticket_id: "s" },
  ]);
  // The watch's own restatement of each position is not a move.
  act(() => {
    send(moved("a", 4));
    send(moved("s", 9, "other"));
  });
  act(() => vi.advanceTimersByTime(TASK_TICKET_COALESCE_MS));
  expect(invalidate).not.toHaveBeenCalled();

  act(() => {
    send(moved("s", 10, "other"));
    send(moved("a", 5));
    // Another view's ticket on the same socket is not this list's.
    send(moved("elsewhere", 99));
  });
  act(() => vi.advanceTimersByTime(TASK_TICKET_COALESCE_MS - 1));
  expect(invalidate).not.toHaveBeenCalled();
  act(() => vi.advanceTimersByTime(1));
  expect(invalidate).toHaveBeenCalledTimes(1);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: KEY, exact: true }, { cancelRefetch: false });
});

it("re-reads the list when a watched task goes away", () => {
  mount([task("a")]);
  act(() => send({ type: "ticket_removed", project_id: "board", ticket_id: "a" }));
  act(() => vi.advanceTimersByTime(TASK_TICKET_COALESCE_MS));
  expect(invalidate).toHaveBeenCalledTimes(1);
});

it("keeps one watch set, its pending re-read and its positions across a changed list", () => {
  const view = mount([task("a"), task("b")]);
  act(() => {
    send(moved("a", 1));
    send(moved("b", 1));
  });
  // b moves while the list re-reads; the read that comes back has a finished.
  act(() => send(moved("b", 2)));
  view.rerender({ rows: [task("a", { state: "done" }), task("b"), task("c")] });
  expect(sets).toHaveLength(1);
  expect(sets[0].stopped).toBe(false);
  expect(sets[0].tickets).toEqual([
    { project_id: "board", ticket_id: "b" },
    { project_id: "board", ticket_id: "c" },
  ]);
  act(() => vi.advanceTimersByTime(TASK_TICKET_COALESCE_MS));
  expect(invalidate).toHaveBeenCalledTimes(1);

  // The new watch restates b where it was last heard: no move, so no re-read.
  act(() => {
    send(moved("b", 2));
    send(moved("c", 3));
    send(moved("a", 8));
  });
  act(() => vi.advanceTimersByTime(TASK_TICKET_COALESCE_MS));
  expect(invalidate).toHaveBeenCalledTimes(1);

  view.unmount();
  expect(sets[0].stopped).toBe(true);
});
