import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";

import {
  composite,
  contrastRatio,
  parseColor,
  type ParsedColor,
  type Rgb,
} from "@/lib/colorContrast";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { DEFAULT_PALETTE, PALETTES } from "@/lib/themePalette";

import { TaskRow } from "./TaskList";

// WCAG 1.4.3: normal-size text needs 4.5:1 against what's behind it.
const MIN_TEXT_CONTRAST = 4.5;
// The row's hover fill is `hover:bg-muted/40`.
const HOVER_MUTED_ALPHA = 0.4;

const TASK: GlobalTask = {
  id: "t-1",
  number: 1,
  project_id: "p-agent",
  project_name: "Builder",
  title: "Plan the trip",
  latest_update: "Booked the hotel",
  stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
  state: "in_progress",
  canceled: false,
  requested_by: "me@example.com",
  owner_id: null,
  agent: "Builder",
  agent_id: "p-agent",
  target_date: null,
  created_at: 0,
  updated_at: 0,
  ask: null,
  needs_you: false,
  needs_human: null,
  mine: true,
  stuck: false,
};

afterEach(cleanup);

/** The opacity (0–1) the subtitle applies to `text-muted-foreground`, from its classes. */
function subtitleTextOpacity(): number {
  render(
    <MemoryRouter>
      <TaskRow task={TASK} onOpen={() => undefined} />
    </MemoryRouter>,
  );
  const classes = screen.getByTestId("task-row-subtitle-t-1").className.split(/\s+/);
  const textClass = classes.find((name) => /^text-muted-foreground(\/\d+)?$/.test(name));
  expect(textClass, "subtitle uses the muted foreground colour").toBeDefined();
  const modifier = textClass?.split("/")[1];
  return modifier === undefined ? 1 : Number(modifier) / 100;
}

function over(top: ParsedColor, under: Rgb, alphaScale = 1): Rgb {
  return composite({ rgb: top.rgb, alpha: top.alpha * alphaScale }, under);
}

describe("task row subtitle contrast", () => {
  const palette = PALETTES.find((candidate) => candidate.id === DEFAULT_PALETTE);
  if (!palette) throw new Error("default palette is missing");
  const cases = (["light", "dark"] as const).map((mode) => ({
    label: `${palette.id} ${mode}`,
    tokens: palette.tokens[mode],
  }));

  it.each(cases)("meets 4.5:1 on a normal and a hovered row ($label)", ({ label, tokens }) => {
    const opacity = subtitleTextOpacity();
    const page = parseColor(tokens.background).rgb;
    const surfaces: [string, Rgb][] = [
      ["row", over(parseColor(tokens.card), page)],
      ["hovered row", over(parseColor(tokens.muted), page, HOVER_MUTED_ALPHA)],
    ];
    for (const [where, surface] of surfaces) {
      const text = over(parseColor(tokens.mutedForeground), surface, opacity);
      expect(contrastRatio(text, surface), `${label} ${where}`).toBeGreaterThanOrEqual(
        MIN_TEXT_CONTRAST,
      );
    }
  });
});
