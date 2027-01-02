import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { OmniChatViewContext } from "@/components/omniAgents/omniChatViewContext";
import type { ScheduledTaskReview } from "@/lib/scheduledTaskReview";
import {
  sanitizeScheduledInstructions,
  ScheduledTaskChangeReview,
  summarizeScheduledInstructions,
} from "./ScheduledTaskChangeReview";

const ROUTING_ID = "4d2a726e9e5f4b25b6e33e20a619e6ea";

const LONG_INTERNAL_INSTRUCTIONS = [
  "Check open release blockers every weekday morning and post a concise summary.",
  "Highlight anything blocking today's deploy.",
  "",
  "Internal orchestration steps:",
  `1. Call sys_session_message with project_id=${ROUTING_ID} to notify the coordinator.`,
  "2. Call mcp__omnigent__memory_write to record progress for <task_id>.",
  "3. Call sys_scheduled_task_update with {{task_id}} if cadence drifts.",
  " ".repeat(10),
  ...Array.from(
    { length: 40 },
    (_, i) =>
      `Extra diagnostic line ${i + 1} referencing sys_journal_write_status and ${ROUTING_ID} for placeholder [task_id].`,
  ),
].join("\n");

// A create review as the server sends it: the text's summary, and the same without IDs or rules.
function makeReview(
  name = "Weekday Release Check",
  rrule = "FREQ=DAILY;BYHOUR=9",
  overrides: Partial<ScheduledTaskReview> = {},
): ScheduledTaskReview {
  const permission = "Task permission setting: agent default (no task override)";
  return {
    action: "create",
    taskId: null,
    summary: [
      `Agent wants to create scheduled task '${name}'.`,
      permission,
      `Settings: name=${name}, rrule=${rrule}, project_id=${ROUTING_ID}, timezone=America/Los_Angeles`,
    ].join("\n"),
    displaySummary: [
      `Agent wants to create scheduled task '${name}'.`,
      permission,
      `Settings: name=${name}, timezone=America/Los_Angeles`,
    ].join("\n"),
    instructions: LONG_INTERNAL_INSTRUCTIONS,
    storedAsIs: false,
    workflowId: null,
    permissionModeSupplied: true,
    permissionMode: null,
    settings: {
      name,
      rrule,
      project_id: ROUTING_ID,
      timezone: "America/Los_Angeles",
      permission_mode: null,
    },
    ...overrides,
  };
}

const OMNI_CLOSED_INTERNALS = {
  isOmniAgentChat: true,
  showInternals: false,
  setShowInternals: () => {},
};
const OMNI_OPEN_INTERNALS = {
  isOmniAgentChat: true,
  showInternals: true,
  setShowInternals: () => {},
};

function renderCard({
  review = makeReview(),
  pending = true,
  showInternals = false,
}: {
  review?: ScheduledTaskReview;
  pending?: boolean;
  showInternals?: boolean;
} = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ctxValue = showInternals ? OMNI_OPEN_INTERNALS : OMNI_CLOSED_INTERNALS;
  return render(
    <QueryClientProvider client={queryClient}>
      <OmniChatViewContext.Provider value={ctxValue}>
        <ScheduledTaskChangeReview review={review} pending={pending} />
      </OmniChatViewContext.Provider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
});

describe("ScheduledTaskChangeReview sanitization helpers", () => {
  it("produces a short screen-reader-safe preview without raw tools, placeholders, or 32-char IDs", () => {
    expect(LONG_INTERNAL_INSTRUCTIONS.length).toBeGreaterThan(2500);
    const preview = summarizeScheduledInstructions(LONG_INTERNAL_INSTRUCTIONS);
    expect(preview.length).toBeLessThanOrEqual(225);
    expect(preview).toContain("Check open release blockers every weekday morning");
    expect(preview).not.toMatch(/\bsys_[a-z0-9_]+\b/i);
    expect(preview).not.toMatch(/\bmcp__[a-z0-9_]+\b/i);
    expect(preview).not.toMatch(/<task_id>|\{\{task_id\}\}|\[task_id\]/i);
    expect(preview).not.toContain(ROUTING_ID);
  });

  it("falls back to plain-language preview when instructions contain only internal plumbing", () => {
    const onlyPlumbing = [
      `Call sys_session_message for ${ROUTING_ID}`,
      "Update <task_id> via mcp__omnigent__memory_write",
    ].join("\n");
    expect(sanitizeScheduledInstructions(onlyPlumbing)).toBe("");
    expect(summarizeScheduledInstructions(onlyPlumbing)).toBe(
      "Automated task instructions (expand to view details).",
    );
  });
});

describe("ScheduledTaskChangeReview summary", () => {
  it("shows the server's plain summary with the schedule in words", () => {
    const { container } = renderCard();
    const text = container.textContent ?? "";
    expect(text).toContain("Weekday Release Check");
    expect(text).toContain("Schedule: Every day at 9:00 AM");
    expect(text).toContain("timezone=America/Los_Angeles");
    expect(text).not.toContain("rrule=");
    expect(text).not.toContain("FREQ=");
    expect(text).not.toContain(ROUTING_ID);
    expect(text).not.toContain("project_id=");
  });

  it("leaves out a rule it can't put in words", () => {
    const { container } = renderCard({ review: makeReview("Odd Check", "NOT A RULE") });
    expect(container.textContent).toContain("Odd Check");
    expect(container.textContent).not.toContain("Schedule:");
    expect(container.textContent).not.toContain("NOT A RULE");
  });

  it("shows the whole summary when internals are open", () => {
    const { container } = renderCard({ showInternals: true });
    expect(container.textContent).toContain("rrule=FREQ=DAILY;BYHOUR=9");
    expect(container.textContent).toContain(`project_id=${ROUTING_ID}`);
  });
});

describe("ScheduledTaskChangeReview accessibility & collapse behavior", () => {
  it("does not expose raw 2,500+ char instructions, tool names, placeholders, 32-char IDs, or rrule syntax when collapsed", () => {
    const review = makeReview("Hourly Release Check", "FREQ=HOURLY;INTERVAL=2;BYMINUTE=0");
    const { container } = renderCard({
      review,
      pending: true,
      showInternals: false,
    });

    const preview = screen.getByTestId("scheduled-task-instructions-start");
    expect(preview.textContent).toContain("Check open release blockers");
    expect(preview.textContent!.length).toBeLessThanOrEqual(225);

    const fullDomText = container.textContent ?? "";
    expect(fullDomText).toContain("Every 2 hours");
    expect(fullDomText).not.toContain("rrule=");
    expect(fullDomText).not.toContain("FREQ=");
    expect(fullDomText).not.toContain("INTERVAL=");
    expect(fullDomText).not.toContain("BYMINUTE=");
    expect(fullDomText).not.toContain("sys_session_message");
    expect(fullDomText).not.toContain("mcp__omnigent__memory_write");
    expect(fullDomText).not.toContain("sys_scheduled_task_update");
    expect(fullDomText).not.toContain("<task_id>");
    expect(fullDomText).not.toContain("{{task_id}}");
    expect(fullDomText).not.toContain("[task_id]");
    expect(fullDomText).not.toContain(ROUTING_ID);
    expect(fullDomText.length).toBeLessThan(600);
  });

  it("keeps internal routing out of expanded instructions when internals are closed, and shows them when internals are open", () => {
    const { container, rerender } = renderCard({
      pending: true,
      showInternals: false,
    });

    fireEvent.click(screen.getByRole("button", { name: "Show full instructions" }));
    expect(screen.queryByTestId("scheduled-task-instructions-start")).toBeNull();

    const closedInternalsText = container.textContent ?? "";
    expect(closedInternalsText).toContain("Check open release blockers");
    expect(closedInternalsText).not.toContain("sys_session_message");
    expect(closedInternalsText).not.toContain("mcp__omnigent__memory_write");
    expect(closedInternalsText).not.toContain("<task_id>");
    expect(closedInternalsText).not.toContain(ROUTING_ID);

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={queryClient}>
        <OmniChatViewContext.Provider value={OMNI_OPEN_INTERNALS}>
          <ScheduledTaskChangeReview review={makeReview()} pending />
        </OmniChatViewContext.Provider>
      </QueryClientProvider>,
    );

    expect(container.textContent).toContain("sys_session_message");
  });

  it("auto-collapses after Reject (pending=false) and leaks zero raw tool names, placeholders, or routing IDs", () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container, rerender } = render(
      <QueryClientProvider client={queryClient}>
        <OmniChatViewContext.Provider value={OMNI_CLOSED_INTERNALS}>
          <ScheduledTaskChangeReview review={makeReview()} pending />
        </OmniChatViewContext.Provider>
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Show full instructions" }));
    expect(screen.queryByTestId("scheduled-task-instructions-start")).toBeNull();

    // Simulate user clicking Reject -> pending transitions to false.
    rerender(
      <QueryClientProvider client={queryClient}>
        <OmniChatViewContext.Provider value={OMNI_CLOSED_INTERNALS}>
          <ScheduledTaskChangeReview review={makeReview()} pending={false} />
        </OmniChatViewContext.Provider>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId("scheduled-task-instructions-start")).toBeInTheDocument();
    const resolvedText = container.textContent ?? "";
    expect(resolvedText).not.toContain("rrule=");
    expect(resolvedText).not.toContain("FREQ=");
    expect(resolvedText).not.toContain("BYMINUTE=");
    expect(resolvedText).not.toContain("sys_session_message");
    expect(resolvedText).not.toContain("mcp__omnigent__memory_write");
    expect(resolvedText).not.toContain("<task_id>");
    expect(resolvedText).not.toContain("{{task_id}}");
    expect(resolvedText).not.toContain(ROUTING_ID);
    expect(resolvedText.length).toBeLessThan(600);
  });
});
