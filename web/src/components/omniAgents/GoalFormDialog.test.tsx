import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Goal } from "@/lib/goalsApi";
import { GoalFormDialog } from "./GoalFormDialog";

const goal: Goal = {
  id: "g1",
  agent_id: "a1",
  title: "Keep inbox under 10",
  description: "Under ten unread at close.",
  status: "paused",
  priority: "high",
  created_by: "user",
  created_at: 1,
  updated_at: 1,
  active_tasks: 0,
  done_tasks: 0,
  needs_you_count: 0,
  projects_count: 0,
};

describe("GoalFormDialog", () => {
  it("creates a goal with only a title and defaults priority to normal", async () => {
    const onCreate = vi.fn().mockResolvedValue(undefined);
    const onOpenChange = vi.fn();
    render(<GoalFormDialog open mode="create" onOpenChange={onOpenChange} onCreate={onCreate} />);

    const submit = screen.getByRole("button", { name: "Create goal" });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Title/), { target: { value: "  Ship onboarding  " } });
    expect(submit).toBeEnabled();
    fireEvent.click(submit);

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(onCreate).toHaveBeenCalledWith({
      title: "Ship onboarding",
      description: null,
      priority: "normal",
    });
  });

  it("offers an owner choice when given owner options", async () => {
    const onCreate = vi.fn().mockResolvedValue(undefined);
    render(
      <GoalFormDialog
        open
        mode="create"
        onOpenChange={vi.fn()}
        onCreate={onCreate}
        ownerOptions={[
          { agentId: null, label: "Personal" },
          { agentId: "a1", label: "Research agent" },
        ]}
      />,
    );

    fireEvent.change(screen.getByLabelText(/Title/), { target: { value: "Read more" } });
    fireEvent.change(screen.getByLabelText("Owner"), { target: { value: "a1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));

    await waitFor(() => expect(onCreate).toHaveBeenCalled());
    expect(onCreate.mock.calls[0][0]).toMatchObject({ title: "Read more", agent_id: "a1" });
  });

  it("edits an existing goal, including its status", async () => {
    const onUpdate = vi.fn().mockResolvedValue(undefined);
    render(
      <GoalFormDialog open mode="edit" goal={goal} onOpenChange={vi.fn()} onUpdate={onUpdate} />,
    );

    expect(screen.getByRole("heading", { name: "Edit goal" })).toBeInTheDocument();
    expect(screen.getByLabelText(/Title/)).toHaveValue("Keep inbox under 10");
    expect(screen.queryByLabelText("Owner")).toBeNull();

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "achieved" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(onUpdate).toHaveBeenCalled());
    expect(onUpdate).toHaveBeenCalledWith({
      title: "Keep inbox under 10",
      description: "Under ten unread at close.",
      priority: "high",
      status: "achieved",
    });
  });

  it("shows the error and stays open when saving fails", async () => {
    const onOpenChange = vi.fn();
    const onCreate = vi.fn().mockRejectedValue(new Error("Goal limit reached"));
    render(<GoalFormDialog open mode="create" onOpenChange={onOpenChange} onCreate={onCreate} />);
    fireEvent.change(screen.getByLabelText(/Title/), { target: { value: "Plan" } });
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Goal limit reached"));
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });
});
