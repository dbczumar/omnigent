import { cleanup, render, screen } from "@testing-library/react";
import { cloneElement, type ReactElement } from "react";
import type * as Recharts from "recharts";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SessionUsage } from "@/lib/usageApi";
import { UsageBreakdownCharts } from "./UsageBreakdownCharts";

// jsdom lays nothing out, so the chart gets the size its container would give it.
vi.mock("recharts", async (importOriginal) => ({
  ...(await importOriginal<typeof Recharts>()),
  ResponsiveContainer: ({
    children,
  }: {
    children: ReactElement<{ width: number; height: number }>;
  }) => cloneElement(children, { width: 360, height: 200 }),
}));

afterEach(cleanup);

function session(id: string, models: Record<string, number>, harness = "codex"): SessionUsage {
  const costUsd = Object.values(models).reduce((sum, cost) => sum + cost, 0);
  return {
    id,
    createdAt: 1_700_000_000,
    updatedAt: 1_700_000_000,
    title: id,
    costUsd,
    models,
    harness,
    otherHarnesses: null,
    llmModel: null,
    agentName: null,
  };
}

function modelLabels(): SVGTextElement[] {
  const chart = screen.getByRole("heading", { name: "Cost by model" }).parentElement!;
  return Array.from(
    chart.querySelectorAll<SVGTextElement>('[data-testid="usage-breakdown-label"]'),
  );
}

describe("UsageBreakdownCharts cost by model", () => {
  it("shows friendly names, costliest first, merging ids that name one model", () => {
    render(
      <UsageBreakdownCharts
        animate={false}
        sessions={[
          session("a", { "claude-opus-5-5": 4, "gpt-5.2-codex": 1 }),
          session("b", { "gateway-claude-opus-5-5": 3, "my-custom-finetune-v2": 2 }),
        ]}
      />,
    );
    const labels = modelLabels();
    expect(labels.map((label) => label.lastChild?.textContent)).toEqual([
      "Claude Opus 5.5",
      "My Custom Finetune v2",
      "GPT-5.2 Codex",
    ]);
    // The raw ids behind a name stay on hover.
    expect(labels[0].querySelector("title")?.textContent).toBe(
      "Claude Opus 5.5\nclaude-opus-5-5\ngateway-claude-opus-5-5",
    );
  });

  it("ends a name too long for its room in an ellipsis instead of clipping its start", () => {
    const long = "acme-very-long-internal-model-name-for-the-nightly-summaries";
    render(<UsageBreakdownCharts animate={false} sessions={[session("a", { [long]: 1 })]} />);
    const [label] = modelLabels();
    const shown = label.lastChild?.textContent ?? "";
    expect(shown.endsWith("…")).toBe(true);
    expect(shown.startsWith("Acme Very Long")).toBe(true);
    // Anchored at the bars' edge, with the full name on hover.
    expect(label).toHaveAttribute("text-anchor", "end");
    expect(label.querySelector("title")?.textContent).toContain(long);
  });
});
