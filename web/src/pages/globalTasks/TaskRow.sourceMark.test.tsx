import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask, GlobalTaskSource } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";
import { sourceFromLabels, sourceOpenLabel, TaskSourceDetail } from "./TaskSourceMark";

const ME = "me@example.com";
const NOW_S = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Reply to a teammate",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: ME,
    owner_id: null,
    agent: "Builder",
    agent_id: "p-agent",
    target_date: null,
    created_at: 0,
    updated_at: 0,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

function source(overrides: Partial<GlobalTaskSource> = {}): GlobalTaskSource {
  return {
    kind: "slack",
    name: "Slack",
    where: "#deploys",
    who: "Sam",
    when: NOW_S - 2 * 3600,
    url: "https://chat.example.com/archives/C1/p2",
    quote: "Can someone look at the failing deploy?",
    automation: { id: "st_1", name: "Watch deploys" },
    ...overrides,
  };
}

function renderRow(row: GlobalTask, onOpen = vi.fn()) {
  render(
    <MemoryRouter>
      <TaskRow task={row} onOpen={onOpen} context={{ viewerId: ME }} />
    </MemoryRouter>,
  );
  return onOpen;
}

/** Points the mouse at the row's source mark and waits out the card's open delay. */
function hoverMark() {
  vi.useFakeTimers();
  const mark = screen.getByTestId("task-row-source-icon-t-1");
  fireEvent.pointerEnter(mark, { pointerType: "mouse" });
  fireEvent.pointerMove(mark, { pointerType: "mouse" });
  act(() => {
    vi.advanceTimersByTime(249);
  });
  expect(screen.queryByTestId("task-row-source-card-t-1")).toBeNull();
  act(() => {
    vi.advanceTimersByTime(1);
  });
  vi.useRealTimers();
  return screen.getByTestId("task-row-source-card-t-1");
}

afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

it.each([
  ["slack", "From Slack", "text-purple-600"],
  ["gmail", "From Gmail", "text-red-600"],
  ["github", "From GitHub", "text-foreground"],
  ["pagerduty", "From PagerDuty", "text-green-600"],
  ["jira", "From Jira", "text-blue-600"],
  ["linear", "From Linear", "text-indigo-600"],
  ["google_calendar", "From Google Calendar", "text-sky-600"],
  ["chat", "From Chat", "lucide-message-square"],
  ["agent", "From Researcher", "lucide-corner-up-right"],
  ["schedule", "From Schedule", "lucide-clock"],
  ["person", "You", "lucide-user"],
])("marks a task from %s with its icon in the source column", (kind, label, iconClass) => {
  const names: Record<string, string> = {
    slack: "Slack",
    gmail: "Gmail",
    github: "GitHub",
    pagerduty: "PagerDuty",
    jira: "Jira",
    linear: "Linear",
    google_calendar: "Google Calendar",
    chat: "Chat",
    agent: "Researcher",
    schedule: "Schedule",
    person: "You",
  };
  // A person's mark names the viewer when they asked, which this row's viewer did.
  renderRow(
    task({
      source: source({ kind, name: names[kind], ...(kind === "person" ? { who: ME } : {}) }),
    }),
  );
  const cell = screen.getByTestId("task-row-source-cell-t-1");
  const mark = within(cell).getByRole("img", { name: label });
  expect(mark.querySelector("svg")).toHaveClass(iconClass);
  // The source sits just left of the agent.
  expect(cell.nextElementSibling).toBe(screen.getByTestId("task-row-agent-t-1"));
});

it("keeps an empty source column for a task filed before sources were kept", () => {
  renderRow(task({ source: null }));
  const cell = screen.getByTestId("task-row-source-cell-t-1");
  expect(cell).toBeEmptyDOMElement();
  // Same width as a marked row's, so the agents still line up.
  expect(cell).toHaveClass("size-[18px]");
  expect(screen.getByTestId("task-row-line-t-1").className).toContain(
    "grid-cols-[15px_minmax(0,1fr)_fit-content(132px)_18px_18px_58px_24px]",
  );
});

it("shows nothing for a kind this app doesn't know", () => {
  renderRow(task({ source: source({ kind: "carrier_pigeon", name: "Pigeon" }) }));
  expect(screen.getByTestId("task-row-source-cell-t-1")).toBeEmptyDOMElement();
});

it("shows where, who, when, the automation, the quote and a link on hover", () => {
  renderRow(task({ source: source() }));
  const card = hoverMark();
  expect(within(card).getByTestId("task-row-source-card-t-1-title")).toHaveTextContent(
    "Slack · #deploys",
  );
  expect(within(card).getByTestId("task-row-source-card-t-1-meta")).toHaveTextContent(
    "Sam · 2 hours ago · filed by Watch deploys",
  );
  const quote = within(card).getByTestId("task-row-source-card-t-1-quote");
  expect(quote).toHaveTextContent("Can someone look at the failing deploy?");
  expect(quote).toHaveClass("line-clamp-4", "border-l-2");
  const open = within(card).getByRole("link", { name: "Open in Slack" });
  expect(open).toHaveAttribute("href", "https://chat.example.com/archives/C1/p2");
  expect(open).toHaveAttribute("target", "_blank");
  expect(open.getAttribute("rel")).toContain("noopener");
});

it("leaves out the parts a source doesn't record, and has no button without a link", () => {
  renderRow(
    task({
      source: source({
        kind: "agent",
        name: "Researcher",
        where: null,
        who: null,
        url: null,
        quote: null,
        automation: null,
      }),
    }),
  );
  const card = hoverMark();
  expect(within(card).getByTestId("task-row-source-card-t-1-title")).toHaveTextContent(
    /^Researcher$/,
  );
  expect(within(card).getByTestId("task-row-source-card-t-1-meta")).toHaveTextContent(
    /^2 hours ago$/,
  );
  expect(within(card).queryByTestId("task-row-source-card-t-1-quote")).toBeNull();
  expect(within(card).queryByRole("link")).toBeNull();
});

it("never links a source whose url isn't a web link", () => {
  renderRow(task({ source: source({ url: "javascript:alert(1)" }) }));
  expect(within(hoverMark()).queryByRole("link")).toBeNull();
  cleanup();
  renderRow(task({ source: source({ url: "https://" }) }));
  expect(within(hoverMark()).queryByRole("link")).toBeNull();
});

it("says which site the source's link opens", () => {
  renderRow(task({ source: source() }));
  expect(within(hoverMark()).getByTestId("task-row-source-card-t-1-open-host")).toHaveTextContent(
    /^chat\.example\.com$/,
  );
});

it("opens the card when the mark takes keyboard focus", () => {
  renderRow(task({ source: source() }));
  vi.useFakeTimers();
  const mark = screen.getByTestId("task-row-source-icon-t-1");
  expect(mark).toHaveAttribute("tabindex", "0");
  act(() => {
    mark.focus();
  });
  act(() => {
    vi.advanceTimersByTime(250);
  });
  vi.useRealTimers();
  expect(screen.getByTestId("task-row-source-card-t-1")).toBeInTheDocument();
});

it("names a person's request You when the viewer asked, else their name, from their email when only that is known", () => {
  renderRow(task({ source: source({ kind: "person", name: "You", where: null, who: ME }) }));
  const card = hoverMark();
  expect(within(card).getByTestId("task-row-source-card-t-1-title")).toHaveTextContent(/^You$/);
  // The title already names the viewer, so the meta line doesn't repeat it.
  expect(within(card).getByTestId("task-row-source-card-t-1-meta")).not.toHaveTextContent(ME);
  cleanup();

  renderRow(
    task({
      source: source({
        kind: "person",
        name: "Alice Example",
        where: null,
        who: "alice@example.com",
      }),
    }),
  );
  expect(screen.getByRole("img", { name: "Alice Example" })).toBeInTheDocument();
  cleanup();

  renderRow(
    task({
      source: source({ kind: "person", name: "You", where: null, who: "alice@example.com" }),
    }),
  );
  // Only the email is known, so the name comes from it, as the Requested-by row writes it.
  expect(screen.getByRole("img", { name: "Alice" })).toBeInTheDocument();
  cleanup();

  // A single-user server's one person is always the viewer, even before identity loads.
  renderRow(task({ source: source({ kind: "person", name: "You", where: null, who: "local" }) }));
  expect(screen.getByRole("img", { name: "You" })).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "local" })).toBeNull();
  cleanup();
});

it("names a copy of a request filed on another board Someone, with no email", () => {
  renderRow(task({ source: source({ kind: "person", name: "Someone", where: null, who: null }) }));
  expect(screen.getByRole("img", { name: "Someone" })).toBeInTheDocument();
  const card = hoverMark();
  expect(within(card).getByTestId("task-row-source-card-t-1-title")).toHaveTextContent(/^Someone$/);
  expect(document.body).not.toHaveTextContent("A person");
});

it.each([
  ["slack", "Open in Slack"],
  ["gmail", "Open in Gmail"],
  ["pagerduty", "Open incident"],
  ["github", "Open issue"],
  ["jira", "Open issue"],
  ["linear", "Open issue"],
  ["google_calendar", "Open event"],
  ["chat", "Open message"],
  ["agent", "Open message"],
])("labels %s's button %s", (kind, label) => {
  expect(sourceOpenLabel(kind)).toBe(label);
});

it.each([
  ["https://github.com/o/r/pull/9", "Open PR"],
  ["https://github.com/o/r/pull/9/files", "Open PR"],
  ["https://github.com/o/r/pull/9#issuecomment-1", "Open PR"],
  ["https://github.com/o/r/issues/9", "Open issue"],
  ["https://github.com/o/r/pulls", "Open issue"],
  ["https://github.com/o/r/pull/9x", "Open issue"],
  ["https://example.com/o/r/pull/9", "Open issue"],
])("labels a GitHub source at %s %s", (url, label) => {
  expect(sourceOpenLabel("github", url)).toBe(label);
});

it("labels a pull request's source button Open PR on its card", () => {
  renderRow(
    task({
      source: source({ kind: "github", name: "GitHub", url: "https://github.com/o/r/pull/9" }),
    }),
  );
  const card = hoverMark();
  expect(within(card).getByRole("link", { name: "Open PR" })).toHaveAttribute(
    "href",
    "https://github.com/o/r/pull/9",
  );
  expect(within(card).queryByRole("link", { name: "Open issue" })).toBeNull();
});

it("labels a task detail's Source row Open PR for a pull request and Open issue otherwise", () => {
  const github = (url: string) => source({ kind: "github", name: "GitHub", url });
  render(<TaskSourceDetail source={github("https://github.com/o/r/pull/9")} viewerId={ME} />);
  expect(screen.getByTestId("task-detail-source-open")).toHaveTextContent(/^Open PR$/);
  cleanup();
  render(<TaskSourceDetail source={github("https://github.com/o/r/issues/9")} viewerId={ME} />);
  expect(screen.getByTestId("task-detail-source-open")).toHaveTextContent(/^Open issue$/);
});

it("opens the task, not the source, when its mark is tapped or clicked", () => {
  const onOpen = renderRow(task({ source: source() }));
  fireEvent.pointerDown(screen.getByTestId("task-row-source-icon-t-1"), { pointerType: "touch" });
  fireEvent.click(screen.getByTestId("task-row-source-icon-t-1"));
  expect(onOpen).toHaveBeenCalledTimes(1);
  // A touch never opens the hover card.
  expect(screen.queryByTestId("task-row-source-card-t-1")).toBeNull();
});

it("keeps a click inside the card from also opening the task", () => {
  const onOpen = renderRow(task({ source: source() }));
  const card = hoverMark();
  fireEvent.click(within(card).getByRole("link", { name: "Open in Slack" }));
  expect(onOpen).not.toHaveBeenCalled();
});

it("reads a ticket's source labels as the server does, and none without them", () => {
  expect(
    sourceFromLabels([
      { key: "task-source", value: "slack" },
      {
        key: "task-source-meta",
        value: JSON.stringify({
          name: "Slack",
          where: "#deploys",
          who: "Sam",
          when: 1_700_000_000,
          automation_id: "st_1",
          automation_name: "Watch deploys",
        }),
      },
      { key: "task-source-url", value: "https://chat.example.com/p2" },
      { key: "task-source-quote", value: "Can someone look?" },
    ]),
  ).toEqual({
    kind: "slack",
    name: "Slack",
    where: "#deploys",
    who: "Sam",
    when: 1_700_000_000,
    url: "https://chat.example.com/p2",
    quote: "Can someone look?",
    automation: { id: "st_1", name: "Watch deploys" },
  });
  expect(sourceFromLabels([{ key: "task-source", value: "chat" }])).toEqual({
    kind: "chat",
    name: "Chat",
    where: null,
    who: null,
    when: null,
    url: null,
    quote: null,
    automation: null,
  });
  expect(sourceFromLabels([{ key: "category", value: "Bug fix" }])).toBeNull();
});

it("links a chat source with an in-app /c/<session_id> path as Open chat", () => {
  expect(sourceOpenLabel("chat", "/c/sess_abc123")).toBe("Open chat");
  renderRow(
    task({
      source: source({
        kind: "chat",
        name: "Chat",
        where: null,
        url: "/c/sess_abc123",
        quote: null,
      }),
    }),
  );
  const link = within(hoverMark()).getByTestId("task-row-source-card-t-1-open");
  expect(link).toHaveTextContent(/^Open chat$/);
  expect(link).toHaveAttribute("href", "/c/sess_abc123");
  expect(link).not.toHaveAttribute("target");
});

it("renders without crashing when stage is omitted alongside latest_update", () => {
  const withoutStage = {
    ...task({ latest_update: "Investigating consumer lag" }),
    stage: undefined,
  } as unknown as GlobalTask;
  renderRow(withoutStage);
  expect(screen.getByText(withoutStage.title)).toBeInTheDocument();
});
