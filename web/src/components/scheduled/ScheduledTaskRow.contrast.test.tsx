// Contrast check for the schedule line under each automation's name (WCAG 1.4.3, 4.5:1 for
// normal text). It reads the opacity modifier the row puts on `text-muted-foreground` and
// composites the palette's muted foreground over the row's surfaces in light and dark mode.

import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ScheduledTaskRow } from "./ScheduledTaskRow";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { composite, contrastRatio, parseColor, type Rgb } from "@/lib/colorContrast";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { DEFAULT_PALETTE, PALETTES } from "@/lib/themePalette";

function task(overrides: Partial<ScheduledTask> = {}): ScheduledTask {
  return {
    id: "st_1",
    name: "Nightly triage",
    prompt: "Triage",
    rrule: "FREQ=DAILY;BYHOUR=8;BYMINUTE=0",
    ownerUserId: null,
    agentId: "ag_1",
    timezone: "UTC",
    createdAt: 1,
    updatedAt: 2,
    modelOverride: null,
    reasoningEffort: null,
    permissionMode: null,
    mcpServices: [],
    sessionMode: "new",
    sessionId: null,
    workspace: null,
    hostId: null,
    executionTarget: "connected_host",
    projectId: null,
    state: "active",
    lastRunAt: null,
    lastRunStatus: null,
    lastRunConversationId: null,
    nextRunAt: null,
    ...overrides,
  };
}

function renderRow(t: ScheduledTask) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  render(
    <QueryClientProvider client={queryClient}>
      <CapabilitiesProvider info={{ ...FALLBACK_SERVER_INFO, features: {} }}>
        <MemoryRouter>
          <TooltipProvider>
            <ScheduledTaskRow
              task={t}
              now={new Date("2026-03-10T12:00:00Z")}
              onEdit={vi.fn()}
              onPauseToggle={vi.fn()}
              onRunNow={vi.fn()}
              onDelete={vi.fn()}
              busy={false}
            />
          </TooltipProvider>
        </MemoryRouter>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

/** The `/NN` opacity on a Tailwind colour class such as `text-muted-foreground/80`, as 0–1. */
function classOpacity(element: HTMLElement, utility: string): number {
  const match = new RegExp(`(?:^|\\s)${utility}(?:/(\\d+))?(?=\\s|$)`).exec(element.className);
  if (!match) throw new Error(`${utility} not found on: ${element.className}`);
  return match[1] === undefined ? 1 : Number(match[1]) / 100;
}

function opaque(value: string, under: Rgb): Rgb {
  return composite(parseColor(value), under);
}

const palette = PALETTES.find((p) => p.id === DEFAULT_PALETTE);
if (!palette) throw new Error("default palette missing");

afterEach(cleanup);

describe.each(["active", "paused"] as const)("schedule line contrast (%s row)", (state) => {
  describe.each(["light", "dark"] as const)("%s mode", (mode) => {
    const tokens = palette.tokens[mode];
    const page = parseColor(tokens.background).rgb;
    const card = opaque(tokens.card, page);
    // Rows lighten to `hover:bg-muted/40` under the pointer.
    const muted = parseColor(tokens.muted);
    const hovered = composite({ rgb: muted.rgb, alpha: muted.alpha * 0.4 }, card);

    it.each([
      ["card", card],
      ["hovered card", hovered],
    ] as const)("is at least 4.5:1 on the %s", (_surface, surface) => {
      renderRow(task({ state }));
      const line = screen.getByTestId("task-schedule-line");
      expect(screen.getByTestId("task-schedule-text").textContent).toContain("8:00");
      const foreground = parseColor(tokens.mutedForeground);
      const painted = composite(
        {
          rgb: foreground.rgb,
          alpha: foreground.alpha * classOpacity(line, "text-muted-foreground"),
        },
        surface,
      );
      expect(contrastRatio(painted, surface)).toBeGreaterThanOrEqual(4.5);
    });
  });
});
