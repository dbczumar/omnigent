import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProjectHeaderChips } from "./ProjectHeaderChips";
import { projectLeadId, storedProjectLead } from "./projectLead";

afterEach(cleanup);

const now = new Date(2026, 11, 27, 9);

it("shows the target date with time left and the person who leads, and no status", () => {
  render(<ProjectHeaderChips targetDate="2027-01-01" leadId="ann.lee@example.com" now={now} />);
  expect(screen.getByTestId("project-target-date")).toHaveTextContent("Jan 1 · in 5 days");
  const chip = screen.getByTestId("project-lead-chip");
  expect(chip).toHaveTextContent("Ann leads");
  expect(chip).toHaveAccessibleName("Project lead: Ann Lee");
  expect(chip.querySelector('[data-testid="factory-avatar"]')).toHaveTextContent("AL");
  expect(screen.getByTestId("project-header-chips")).not.toHaveTextContent(/risk|on track/i);
});

it("leaves the date out when the project has none", () => {
  render(<ProjectHeaderChips targetDate={undefined} leadId="ann.lee@example.com" now={now} />);
  expect(screen.queryByTestId("project-target-date")).toBeNull();
  expect(screen.getByTestId("project-lead-chip")).toHaveTextContent("Ann leads");
});

it("renders nothing with neither a date nor a lead", () => {
  render(<ProjectHeaderChips targetDate="not a day" leadId={null} now={now} />);
  expect(screen.queryByTestId("project-header-chips")).toBeNull();
});

it("the owner leads unless the project names another person", () => {
  expect(projectLeadId({}, "owner@example.com")).toBe("owner@example.com");
  expect(projectLeadId({ lead: "  " }, "owner@example.com")).toBe("owner@example.com");
  expect(projectLeadId({ lead: " bo@example.com " }, "owner@example.com")).toBe("bo@example.com");
  // The server stores config untyped.
  expect(storedProjectLead({ lead: 7 } as unknown as { lead: string })).toBeNull();
  expect(projectLeadId(undefined, null)).toBeNull();
});

it("collapsed, each chip keeps its icon and its name for assistive tech", () => {
  render(
    <ProjectHeaderChips targetDate="2027-01-01" leadId="ann.lee@example.com" now={now} collapsed />,
  );
  const date = screen.getByTestId("project-target-date");
  expect(date.querySelector("[data-fit-give]")).toHaveClass("max-w-0");
  expect(date).toHaveTextContent("Jan 1 · in 5 days");
  expect(screen.getByTestId("project-lead-chip")).toHaveAccessibleName("Project lead: Ann Lee");
});
