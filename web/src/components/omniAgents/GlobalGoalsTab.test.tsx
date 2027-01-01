import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useCreateGoal, useDeleteGoal, useGlobalGoals, useUpdateGoal } from "@/hooks/useGoals";
import type { Goal } from "@/lib/goalsApi";
import { GlobalGoalsTab } from "./GlobalGoalsTab";

vi.mock("@/hooks/useGoals", () => ({
  useGlobalGoals: vi.fn(),
  useCreateGoal: vi.fn(),
  useUpdateGoal: vi.fn(),
  useDeleteGoal: vi.fn(),
}));

function goal(overrides: Partial<Goal>): Goal {
  return {
    id: "g",
    agent_id: "a1",
    agent_name: "Research agent",
    title: "Goal",
    description: null,
    status: "active",
    priority: "normal",
    created_by: "user",
    created_at: 1,
    updated_at: 1,
    active_tasks: 0,
    done_tasks: 0,
    needs_you_count: 0,
    projects_count: 0,
    ...overrides,
  };
}

const goals: Goal[] = [
  goal({
    id: "g1",
    title: "Keep inbox under 10",
    active_tasks: 2,
    done_tasks: 4,
    needs_you_count: 1,
    updated_at: 5,
  }),
  goal({
    id: "g2",
    agent_id: null,
    agent_name: null,
    title: "Read more books",
    active_tasks: 3,
    projects_count: 1,
    updated_at: 9,
  }),
];

beforeEach(() => {
  vi.mocked(useGlobalGoals).mockReturnValue({
    data: goals,
    isLoading: false,
    isError: false,
  } as unknown as ReturnType<typeof useGlobalGoals>);
  vi.mocked(useCreateGoal).mockReturnValue({ mutateAsync: vi.fn() } as unknown as ReturnType<
    typeof useCreateGoal
  >);
  vi.mocked(useUpdateGoal).mockReturnValue({ mutateAsync: vi.fn() } as unknown as ReturnType<
    typeof useUpdateGoal
  >);
  vi.mocked(useDeleteGoal).mockReturnValue({ mutateAsync: vi.fn() } as unknown as ReturnType<
    typeof useDeleteGoal
  >);
});

describe("GlobalGoalsTab", () => {
  it("groups goals into agent and personal sections with counts", () => {
    render(<GlobalGoalsTab onViewTasks={vi.fn()} />);

    const agentGroup = screen.getByRole("region", { name: "Agent goals" });
    const personalGroup = screen.getByRole("region", { name: "Your personal goals" });
    expect(within(agentGroup).getByText("(1)")).toBeInTheDocument();
    expect(within(personalGroup).getByText("(1)")).toBeInTheDocument();
    expect(within(agentGroup).getByText("1 needs you")).toBeInTheDocument();
    expect(within(agentGroup).getByText("1 needs you · 2 active · 4 done")).toBeInTheDocument();
    expect(within(personalGroup).getByText("3 active · 1 project")).toBeInTheDocument();
  });

  it("opens a goal's tasks from the row and from View tasks", () => {
    const onViewTasks = vi.fn();
    render(<GlobalGoalsTab onViewTasks={onViewTasks} />);

    fireEvent.click(screen.getByRole("button", { name: /^Keep inbox under 10/ }));
    expect(onViewTasks).toHaveBeenLastCalledWith("g1");

    const personalGroup = screen.getByRole("region", { name: "Your personal goals" });
    fireEvent.click(within(personalGroup).getByRole("button", { name: "View tasks →" }));
    expect(onViewTasks).toHaveBeenLastCalledWith("g2");
    expect(onViewTasks).toHaveBeenCalledTimes(2);
  });

  it("filters by owner", () => {
    render(<GlobalGoalsTab onViewTasks={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "Personal" }));
    expect(screen.queryByRole("region", { name: "Agent goals" })).toBeNull();
    expect(screen.getByRole("region", { name: "Your personal goals" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Agents" }));
    expect(screen.getByRole("region", { name: "Agent goals" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Your personal goals" })).toBeNull();
  });

  it("searches titles and agent names", () => {
    render(<GlobalGoalsTab onViewTasks={vi.fn()} />);

    fireEvent.change(screen.getByRole("searchbox", { name: "Search goals" }), {
      target: { value: "research" },
    });
    expect(screen.getByRole("button", { name: /^Keep inbox under 10/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read more books" })).toBeNull();
  });

  it("requests the selected status and shows the hint", () => {
    render(<GlobalGoalsTab onViewTasks={vi.fn()} />);

    expect(screen.getByText("Click any goal to filter its tasks.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Active" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByRole("button", { name: "Paused" }));
    expect(vi.mocked(useGlobalGoals)).toHaveBeenLastCalledWith({ status: "paused" });
  });

  it("offers Personal and each agent when creating a goal", () => {
    render(
      <GlobalGoalsTab onViewTasks={vi.fn()} agents={[{ id: "a1", name: "Research agent" }]} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "+ New goal" }));

    const owner = screen.getByRole("combobox", { name: "Owner" }) as HTMLSelectElement;
    expect(within(owner).getByRole("option", { name: "Personal" })).toBeInTheDocument();
    expect(within(owner).getByRole("option", { name: "Research agent" })).toBeInTheDocument();
  });
});
