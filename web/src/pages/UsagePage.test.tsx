import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, it, vi } from "vitest";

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
