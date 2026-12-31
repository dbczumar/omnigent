import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useUsageReport } from "@/hooks/useUsageReport";
import { expectSharedPageHeader } from "@/test/pageHeader";

import { UsagePage } from "./UsagePage";

// The report comes from the server; the header doesn't depend on it, so it stays loading.
vi.mock("@/hooks/useUsageReport", () => ({ useUsageReport: vi.fn() }));

afterEach(cleanup);

describe("UsagePage", () => {
  it("renders the shared page header", () => {
    vi.mocked(useUsageReport).mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useUsageReport>);
    render(<UsagePage />);
    expectSharedPageHeader({
      title: "Usage",
      subtitle: "What your sessions have cost, by day and by session.",
    });
  });
});

describe("UsagePage date range", () => {
  it("uses the shared gray filter tabs with one short label set", () => {
    vi.mocked(useUsageReport).mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useUsageReport>);
    render(<UsagePage />);
    const group = screen.getByRole("group", { name: "Date range" });
    const buttons = within(group).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual(["7d", "30d", "90d", "All", "Custom"]);
    const selected = screen.getByTestId("usage-range-30d");
    expect(selected).toHaveAttribute("aria-pressed", "true");
    expect(selected).toHaveClass("bg-muted", "text-foreground");
    expect(selected).not.toHaveClass("bg-primary");

    fireEvent.click(screen.getByTestId("usage-range-7d"));
    expect(screen.getByTestId("usage-range-7d")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("usage-range-30d")).toHaveAttribute("aria-pressed", "false");
  });
});

describe("UsagePage custom date range", () => {
  it("names the start and end date fields after keyboard activation of Custom", async () => {
    vi.mocked(useUsageReport).mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useUsageReport>);
    const user = userEvent.setup();
    render(<UsagePage />);

    screen.getByTestId("usage-range-custom").focus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("usage-range-custom")).toHaveAttribute("aria-pressed", "true");

    const start = screen.getByLabelText("Start date") as HTMLInputElement;
    const end = screen.getByLabelText("End date") as HTMLInputElement;
    expect(start).not.toBe(end);
    expect(start).toHaveAttribute("type", "date");
    expect(end).toHaveAttribute("type", "date");
    expect(start).toHaveAccessibleName("Start date");
    expect(end).toHaveAccessibleName("End date");
    // Defaults: the last 30 days up to today.
    expect(start.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(end.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(start.value < end.value).toBe(true);

    // Native date entry still works and keeps start <= end.
    fireEvent.change(start, { target: { value: "2026-01-05" } });
    fireEvent.change(end, { target: { value: "2026-01-02" } });
    expect(screen.getByLabelText("End date")).toHaveValue("2026-01-02");
    expect(screen.getByLabelText("Start date")).toHaveValue("2026-01-02");
  });
});
