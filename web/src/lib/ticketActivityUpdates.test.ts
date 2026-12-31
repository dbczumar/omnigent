import { beforeEach, expect, it, vi } from "vitest";
import { factoryUpdatesSocket } from "./sessionUpdatesSocket";
import { watchTicketActivity, watchTicketSet } from "./ticketActivityUpdates";

vi.mock("./sessionUpdatesSocket", () => ({
  factoryUpdatesSocket: {
    subscribe: vi.fn(() => vi.fn()),
    setWatchedTickets: vi.fn(),
    start: vi.fn(),
    stop: vi.fn(),
  },
  setFactoryUpdatesProject: vi.fn(),
  factoryUpdatesRoute: vi.fn(() => null),
}));

beforeEach(() => {
  vi.clearAllMocks();
});

it("disposes each ticket subscription once without removing another viewer's watch", () => {
  const ticket = { project_id: "project", ticket_id: "ticket" };
  const first = watchTicketActivity(ticket, vi.fn());
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([ticket], {
    force: true,
  });
  const second = watchTicketActivity(ticket, vi.fn());
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([ticket], {
    force: true,
  });
  first();
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([ticket]);
  const calls = vi.mocked(factoryUpdatesSocket.setWatchedTickets).mock.calls.length;
  first();
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenCalledTimes(calls);
  second();
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([]);
});

it("swaps a watch set's tickets in one send, without closing the connection between", () => {
  const a = { project_id: "p", ticket_id: "a" };
  const b = { project_id: "p", ticket_id: "b" };
  const listener = vi.fn();
  const set = watchTicketSet(listener, { background: true });
  set.set([a]);
  expect(factoryUpdatesSocket.start).toHaveBeenCalledTimes(1);
  expect(factoryUpdatesSocket.subscribe).toHaveBeenCalledTimes(1);
  vi.mocked(factoryUpdatesSocket.setWatchedTickets).mockClear();

  set.set([b]);
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenCalledTimes(1);
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith(
    [{ ...b, background: true }],
    { force: true },
  );
  expect(factoryUpdatesSocket.stop).not.toHaveBeenCalled();
  expect(factoryUpdatesSocket.start).toHaveBeenCalledTimes(1);
  expect(factoryUpdatesSocket.subscribe).toHaveBeenCalledTimes(1);

  // An unchanged set sends nothing.
  set.set([b]);
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenCalledTimes(1);

  set.stop();
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([]);
  expect(factoryUpdatesSocket.stop).toHaveBeenCalledTimes(1);
});

it("puts tickets a view shows ahead of those only a list follows", () => {
  const listed = { project_id: "p", ticket_id: "listed" };
  const shown = { project_id: "p", ticket_id: "shown" };
  const list = watchTicketSet(vi.fn(), { background: true });
  list.set([listed, shown]);
  const stop = watchTicketActivity(shown, vi.fn());
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith(
    [shown, { ...listed, background: true }],
    { force: true },
  );
  stop();
  expect(factoryUpdatesSocket.setWatchedTickets).toHaveBeenLastCalledWith([
    { ...listed, background: true },
    { ...shown, background: true },
  ]);
  list.stop();
});
