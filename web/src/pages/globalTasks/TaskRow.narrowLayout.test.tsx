import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { TaskRow } from "./TaskRow";

const ME = "me@example.com";

function needsYouTaskWithGoal(overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id: "t-narrow-1",
    number: 42,
    project_id: "p-agent",
    project_name: "Release QA",
    title:
      "Confirm rollout window, staging verification checklist, and rollback owners before tagging v2.4",
    latest_update: "Waiting on your confirmation",
    stage: { id: "in_progress", name: "In progress", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: ME,
    owner_id: null,
    agent: "Release QA",
    agent_id: "p-agent",
    target_date: null,
    created_at: 0,
    updated_at: 0,
    ask: {
      reason: "question",
      question: "Should we proceed with the Tuesday morning rollout window?",
      responders: [ME],
    },
    needs_you: true,
    needs_human: null,
    mine: true,
    stuck: false,
    goal_id: "g-1",
    goal: {
      id: "g-1",
      title: "Keep weekly release checklist green across all staging and production environments",
    },
    ...overrides,
  };
}

afterEach(cleanup);

function renderRow(task: GlobalTask, onOpen: (t: GlobalTask) => void = () => undefined) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskRow task={task} onOpen={onOpen} context={{ viewerId: ME }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("TaskRow narrow phone/panel layout", () => {
  it("wraps title badges onto their own line so a long goal chip cannot crush the title button to zero width", () => {
    const task = needsYouTaskWithGoal();
    renderRow(task);

    const titleWrap = screen.getByTestId("task-row-title-t-narrow-1");
    expect(titleWrap.className).toContain("@max-[640px]:flex-wrap");

    const opener = titleWrap.querySelector<HTMLButtonElement>("button[data-task-opener]");
    expect(opener).not.toBeNull();
    expect(opener!.className).toContain("@max-[640px]:basis-full");
    expect(opener!.className).toContain("@max-[640px]:w-full");
    expect(opener!.className).toContain("@max-[640px]:min-h-[44px]");

    const goalChip = screen.getByTestId("task-row-goal-t-narrow-1");
    expect(goalChip.className).toContain("min-w-0");
    expect(goalChip.className).not.toContain("shrink-0");
  });

  it("keeps the title opener tappable to open the task and Reply independent to toggle the inline reply panel", () => {
    const onOpen = vi.fn();
    const task = needsYouTaskWithGoal();
    renderRow(task, onOpen);

    const opener = screen
      .getByTestId("task-row-title-t-narrow-1")
      .querySelector<HTMLButtonElement>("button[data-task-opener]")!;
    fireEvent.click(opener);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledWith(task);

    const replyButton = screen.getByTestId("task-row-reply-t-narrow-1");
    fireEvent.click(replyButton);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("task-row-reply-panel-t-narrow-1")).toBeTruthy();
  });
});
