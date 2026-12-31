import { getCachedServerInfo } from "./capabilities";
import {
  factorySettingsSocket,
  factoryUpdatesRoute,
  factoryUpdatesSocket,
  setFactoryUpdatesProject,
  type SessionUpdatesFrame,
} from "./sessionUpdatesSocket";
import { ticketWatchKey, type TicketWatch } from "./sharedSessionUpdates";

// `foreground` counts the watches that aren't background: a ticket any open view shows
// keeps its place ahead of those a list only follows.
const subscriptions = new Map<string, { ticket: TicketWatch; count: number; foreground: number }>();

let projectTimer: ReturnType<typeof setTimeout> | undefined;
let displayedProjectId: string | null = null;

function applyProject(): void {
  clearTimeout(projectTimer);
  projectTimer = undefined;
  setFactoryUpdatesProject(displayedProjectId);
  // The route may have just become a project; a settings watcher can now open.
  syncSettingsSocket();
}

function updateProject(projectId: string | null): void {
  displayedProjectId = projectId;
  if (subscriptions.size === 0) {
    applyProject();
    return;
  }
  clearTimeout(projectTimer);
  projectTimer = setTimeout(applyProject, 500);
}

/** The displayed board selects the route. Only ticket subscriptions own the connection. */
export function showFactoryProject(projectId: string): () => void {
  updateProject(projectId);
  return () => updateProject(null);
}

let settingsWatchers = 0;

/**
 * Keep this tab's settings connection open for an owner's displayed board. It opens
 * with no ticket watch, only while the board's route is a project (not the root
 * fallback), and closes when the last watcher leaves.
 */
export function watchProjectSettings(listener: (frame: SessionUpdatesFrame) => void): () => void {
  const unsubscribe = factorySettingsSocket.subscribe(listener);
  settingsWatchers += 1;
  syncSettingsSocket();
  let disposed = false;
  return () => {
    if (disposed) return;
    disposed = true;
    unsubscribe();
    settingsWatchers -= 1;
    syncSettingsSocket();
  };
}

function syncSettingsSocket(): void {
  const capable = getCachedServerInfo()?.factory_project_settings_changes === true;
  if (settingsWatchers > 0 && capable && factorySettingsSocket.routesToProject()) {
    factorySettingsSocket.start();
  } else if (settingsWatchers === 0) {
    factorySettingsSocket.stop();
  }
}

function retain(ticket: TicketWatch, background: boolean): void {
  const key = ticketWatchKey(ticket);
  const entry = subscriptions.get(key) ?? {
    ticket: { project_id: ticket.project_id, ticket_id: ticket.ticket_id },
    count: 0,
    foreground: 0,
  };
  entry.count += 1;
  if (!background) entry.foreground += 1;
  subscriptions.set(key, entry);
}

function release(ticket: TicketWatch, background: boolean): void {
  const key = ticketWatchKey(ticket);
  const entry = subscriptions.get(key);
  if (entry === undefined) return;
  entry.count -= 1;
  if (!background) entry.foreground -= 1;
  if (entry.count === 0) subscriptions.delete(key);
}

function watchedTickets(): TicketWatch[] {
  const entries = [...subscriptions.values()];
  return [
    ...entries.filter((entry) => entry.foreground > 0).map((entry) => entry.ticket),
    ...entries
      .filter((entry) => entry.foreground === 0)
      .map((entry): TicketWatch => ({ ...entry.ticket, background: true })),
  ];
}

/** Start the transport for the first watch, or stop it after the last, and send the set. */
function sync(wasEmpty: boolean, force: boolean): void {
  if (wasEmpty && subscriptions.size > 0) factoryUpdatesSocket.start();
  if (force) factoryUpdatesSocket.setWatchedTickets(watchedTickets(), { force: true });
  else factoryUpdatesSocket.setWatchedTickets(watchedTickets());
  if (!wasEmpty && subscriptions.size === 0) {
    factoryUpdatesSocket.stop();
    if (projectTimer !== undefined) applyProject();
  }
}

/** The project the tab's Factory connection is routed to; it hears no other project's tickets. */
export function factoryUpdatesRoutedProject(): string | null {
  return factoryUpdatesRoute();
}

/** A set of watched tickets whose members change without the connection closing between. */
export interface TicketWatchSet {
  /** Watch exactly *tickets*: the new ones join before the dropped ones leave. */
  set: (tickets: readonly TicketWatch[]) => void;
  stop: () => void;
}

/**
 * Watch a changing set of tickets with one *listener*, which hears every frame. A
 * *background* set, such as a list's, yields its place under the server's cap to tickets
 * a view shows.
 */
export function watchTicketSet(
  listener: (frame: SessionUpdatesFrame) => void,
  options: { background?: boolean } = {},
): TicketWatchSet {
  const background = options.background === true;
  let current = new Map<string, TicketWatch>();
  let unsubscribe: (() => void) | null = null;
  let stopped = false;
  const set = (tickets: readonly TicketWatch[]) => {
    if (stopped) return;
    const next = new Map(tickets.map((ticket) => [ticketWatchKey(ticket), ticket]));
    const added = [...next].filter(([key]) => !current.has(key));
    const dropped = [...current].filter(([key]) => !next.has(key));
    if (added.length === 0 && dropped.length === 0) return;
    const wasEmpty = subscriptions.size === 0;
    for (const [, ticket] of added) retain(ticket, background);
    for (const [, ticket] of dropped) release(ticket, background);
    current = next;
    if (unsubscribe === null && next.size > 0)
      unsubscribe = factoryUpdatesSocket.subscribe(listener);
    // A new ticket needs its acknowledgement even when the ids sent are unchanged.
    sync(wasEmpty, added.length > 0);
  };
  return {
    set,
    stop: () => {
      set([]);
      stopped = true;
      unsubscribe?.();
      unsubscribe = null;
    },
  };
}

/** Share the Factory tab transport, retaining one watch per open ticket. */
export function watchTicketActivity(
  ticket: TicketWatch,
  listener: (frame: SessionUpdatesFrame) => void,
): () => void {
  const wasEmpty = subscriptions.size === 0;
  retain(ticket, false);
  const unsubscribe = factoryUpdatesSocket.subscribe(listener);
  sync(wasEmpty, true);
  let disposed = false;
  return () => {
    if (disposed) return;
    disposed = true;
    unsubscribe();
    release(ticket, false);
    sync(false, false);
  };
}
