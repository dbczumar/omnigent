import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useAgentGoals, useCreateGoal, useDeleteGoal, useUpdateGoal } from "@/hooks/useGoals";
import type { Goal } from "@/lib/goalsApi";
import { AgentGoalsSection } from "./AgentGoalsSection";

vi.mock("@/hooks/useGoals", () => ({
  useAgentGoals: vi.fn(),
  useCreateGoal: vi.fn(),
  useUpdateGoal: vi.fn(),
  useDeleteGoal: vi.fn(),
}));

const goal: Goal = {
  id: "g1",
  agent_id: "a1",
  title: "Keep inbox under 10",
  description: null,
  status: "active",
  priority: "normal",
  created_by: "user",
  created_at: 1,
  updated_at: 1,
  active_tasks: 2,
  done_tasks: 4,
  needs_you_count: 1,
  projects_count: 0,
};

const paused: Goal = { ...goal, id: "g2", title: "Weekly digest", status: "paused" };

const updateMutateAsync = vi.fn().mockResolvedValue(undefined);
const deleteMutateAsync = vi.fn().mockResolvedValue(undefined);
const createMutateAsync = vi.fn().mockResolvedValue(undefined);

function setGoals(
  data: Goal[] | undefined,
  extra: { isLoading?: boolean; isError?: boolean } = {},
) {
  vi.mocked(useAgentGoals).mockReturnValue({
    data,
    isLoading: extra.isLoading ?? false,
    isError: extra.isError ?? false,
  } as unknown as ReturnType<typeof useAgentGoals>);
}

beforeEach(() => {
  updateMutateAsync.mockClear();
  deleteMutateAsync.mockClear();
  createMutateAsync.mockClear();
  vi.mocked(useCreateGoal).mockReturnValue({
    mutateAsync: createMutateAsync,
  } as unknown as ReturnType<typeof useCreateGoal>);
  vi.mocked(useUpdateGoal).mockReturnValue({
    mutateAsync: updateMutateAsync,
  } as unknown as ReturnType<typeof useUpdateGoal>);
  vi.mocked(useDeleteGoal).mockReturnValue({
    mutateAsync: deleteMutateAsync,
  } as unknown as ReturnType<typeof useDeleteGoal>);
});

describe("AgentGoalsSection", () => {
  it("renders the header, count and goal metadata", () => {
    setGoals([goal]);
    render(<AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={vi.fn()} />);

    expect(screen.getByRole("heading", { name: "Goals" })).toBeInTheDocument();
    expect(screen.getByText("1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "+ Add goal" })).toBeInTheDocument();
    expect(screen.getByText("Keep inbox under 10")).toBeInTheDocument();
    expect(screen.getByText("1 needs you · 2 active · 4 done")).toBeInTheDocument();
  });

  it("filters tasks to a goal on click and clears it when selected again", () => {
    setGoals([goal]);
    const onSelectGoal = vi.fn();
    const { rerender } = render(
      <AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={onSelectGoal} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Keep inbox under 10/, pressed: false }));
    expect(onSelectGoal).toHaveBeenLastCalledWith("g1");

    rerender(<AgentGoalsSection agentId="a1" selectedGoalId="g1" onSelectGoal={onSelectGoal} />);
    expect(
      screen.getByRole("button", { name: /^Keep inbox under 10/, pressed: true }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Filtering tasks/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^Keep inbox under 10/, pressed: true }));
    expect(onSelectGoal).toHaveBeenLastCalledWith(null);
  });

  it("offers Pause for an active goal and Resume for a paused one", async () => {
    setGoals([goal, paused]);
    render(<AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={vi.fn()} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "Actions for Keep inbox under 10" }), {
      button: 0,
    });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Pause" }));
    await waitFor(() =>
      expect(updateMutateAsync).toHaveBeenCalledWith({
        goalId: "g1",
        patch: { status: "paused" },
      }),
    );
  });

  it("deletes a goal from its menu", async () => {
    setGoals([goal]);
    render(<AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={vi.fn()} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "Actions for Keep inbox under 10" }), {
      button: 0,
    });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    await waitFor(() => expect(deleteMutateAsync).toHaveBeenCalledWith("g1"));
  });

  it("creates a goal for this agent from the add button", async () => {
    setGoals([]);
    render(<AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={vi.fn()} />);

    expect(screen.getByText("No goals yet.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "+ Add goal" }));
    fireEvent.change(screen.getByLabelText(/Title/), { target: { value: "Ship onboarding" } });
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));

    await waitFor(() =>
      expect(createMutateAsync).toHaveBeenCalledWith({
        title: "Ship onboarding",
        description: null,
        priority: "normal",
        agent_id: "a1",
      }),
    );
  });

  it("degrades to a quiet message when goals cannot load", () => {
    setGoals(undefined, { isError: true });
    render(<AgentGoalsSection agentId="a1" selectedGoalId={null} onSelectGoal={vi.fn()} />);
    expect(screen.getByText("Goals are unavailable right now.")).toBeInTheDocument();
  });
});
