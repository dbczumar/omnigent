import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ProjectHeaderChips } from "./ProjectHeaderChips";

const lead = vi.hoisted(() => ({
  current: { id: "orchestrator", name: "Lead", is_lead: true } as { name: string } | null,
}));

vi.mock("./useFactoryLead", () => ({
  useFactoryLead: () => ({ lead: lead.current }),
}));

afterEach(() => {
  cleanup();
  lead.current = { name: "Lead" };
});

const now = new Date(2026, 11, 27, 9);

it("shows the target date with time left and the project's lead, and no status", () => {
  render(<ProjectHeaderChips projectId="p1" targetDate="2027-01-01" now={now} />);
  expect(screen.getByTestId("project-target-date")).toHaveTextContent("Jan 1 · in 5 days");
  expect(screen.getByTestId("project-lead-chip")).toHaveAccessibleName("Project lead: Lead");
  expect(screen.getByTestId("project-header-chips")).not.toHaveTextContent(/risk|on track/i);
});

it("leaves the date out when the project has none", () => {
  render(<ProjectHeaderChips projectId="p1" targetDate={undefined} now={now} />);
  expect(screen.queryByTestId("project-target-date")).toBeNull();
  expect(screen.getByTestId("project-lead-chip")).toHaveTextContent("Lead");
});

it("renders nothing with neither a date nor a lead", () => {
  lead.current = null;
  render(<ProjectHeaderChips projectId="p1" targetDate="not a day" now={now} />);
  expect(screen.queryByTestId("project-header-chips")).toBeNull();
});
