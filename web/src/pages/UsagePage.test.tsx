import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useUsageReport } from "@/hooks/useUsageReport";
import type { UsageReport } from "@/lib/usageApi";
import { expectSharedPageHeader } from "@/test/pageHeader";

import { UsagePage } from "./UsagePage";

// The report comes from the server; the header doesn't depend on it, so it stays loading.
vi.mock("@/hooks/useUsageReport", () => ({ useUsageReport: vi.fn() }));
// The Sessions table's links render as plain anchors; routing is out of scope here.
vi.mock("@/lib/routing", () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));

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

function mockReport(report: Partial<UsageReport>) {
  vi.mocked(useUsageReport).mockReturnValue({
    data: {
      costToday: 0,
      costLast7d: 0,
      costLast30d: 0,
      totalCostUsd: 0,
      dailyCosts: [],
      sessions: [],
      ...report,
    },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  } as unknown as ReturnType<typeof useUsageReport>);
}

describe("UsagePage empty range", () => {
  it("shows one compact empty state in place of the cards, charts and table", () => {
    mockReport({});
    render(<UsagePage />);
    expect(screen.getByTestId("usage-empty")).toHaveTextContent("No usage in this date range");
    for (const heading of ["Daily cost", "Cost by harness", "Cost by model", "Sessions"]) {
      expect(screen.queryByRole("heading", { name: heading })).toBeNull();
    }
    for (const text of [/No data/, /No sessions/, /No cost data/, /Total cost/]) {
      expect(screen.queryByText(text)).toBeNull();
    }
  });

  it("keeps the report when the range has a session", () => {
    const now = Math.floor(Date.now() / 1000);
    mockReport({
      sessions: [
        {
          id: "conv_1",
          createdAt: now,
          updatedAt: now,
          title: "Recent session",
          costUsd: 1.5,
          models: { "claude-opus-5-5": 1.5 },
          harness: "codex",
          otherHarnesses: null,
          llmModel: null,
          agentName: null,
        },
      ],
    });
    render(<UsagePage />);
    expect(screen.queryByTestId("usage-empty")).toBeNull();
    expect(screen.getByRole("heading", { name: "Sessions" })).toBeInTheDocument();
  });

  it("gives the custom date inputs a 44px phone touch target", () => {
    mockReport({});
    render(<UsagePage />);
    fireEvent.click(screen.getByTestId("usage-range-custom"));
    const inputs = document.querySelectorAll('input[type="date"]');
    expect(inputs).toHaveLength(2);
    for (const input of inputs) expect(input).toHaveClass("max-md:min-h-11", "max-md:text-base");
    // The empty state stays one line for the custom range too.
    expect(screen.getAllByTestId("usage-empty")).toHaveLength(1);
  });
});
