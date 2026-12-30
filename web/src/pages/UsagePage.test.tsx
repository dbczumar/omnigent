import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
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
