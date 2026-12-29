// The row's grey status pills (Stuck, Overdue, Not started, Paused) need 4.5:1 text contrast in
// every palette and scheme, on a resting and a hovered row.

import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import { composite, contrastRatio, type ParsedColor, type Rgb } from "@/lib/colorContrast";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { themePalettes } from "@/lib/themePalette";
import { appVariables, resolveVariable, type Mode } from "@/test/themeVariables";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";
const now = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Plan the trip",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: ME,
    owner_id: null,
    agent: "Builder",
    agent_id: "p-agent",
    target_date: null,
    created_at: now - 100,
    updated_at: now - 3 * 24 * 60 * 60,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

const PILL_ROWS: [string, GlobalTask][] = [
  ["task-row-stuck-t-stuck", task({ id: "t-stuck", stuck: true, stuck_reason: "no machine" })],
  ["task-row-state-t-open", task({ id: "t-open", started: false })],
  ["task-row-overdue-t-late", task({ id: "t-late", target_date: "2020-01-01" })],
  ["task-row-paused-t-paused", task({ id: "t-paused", paused: "budget" })],
];

/** The CSS colour a Tailwind text or background class paints in one scheme. */
function classColor(classes: string[], utility: "text" | "bg", mode: Mode): string {
  // `text-[10px]` is the pill's size, not its colour.
  const own = (prefix: string) =>
    classes
      .find((name) => name.startsWith(`${prefix}${utility}-`) && !/-\[\d+px\]$/.test(name))
      ?.slice(prefix.length);
  const chosen = (mode === "dark" ? own("dark:") : undefined) ?? own("");
  if (!chosen) throw new Error(`no ${utility} colour in ${classes.join(" ")}`);
  const value = chosen.slice(utility.length + 1);
  const arbitrary = /^\[(?:color:)?(.*)\]$/.exec(value);
  return arbitrary ? arbitrary[1].replaceAll("_", " ") : `var(--${value})`;
}

/** A colour as declared, resolving `var()` and an sRGB `color-mix()` toward black or white. */
function declared(value: string, variables: Map<string, string>): ParsedColor {
  const variable = /^var\((--[\w-]+)\)$/.exec(value);
  if (variable) return resolveVariable(variables, variable[1]);
  const mix = /^color-mix\(in srgb,\s*(var\(--[\w-]+\)),\s*(black|white) (\d+)%\)$/.exec(value);
  if (!mix) throw new Error(`unsupported colour ${value}`);
  // color-mix interpolates premultiplied colours; the second colour is opaque.
  const base = declared(mix[1], variables);
  const toward = mix[2] === "black" ? 0 : 255;
  const weight = Number(mix[3]) / 100;
  const alpha = base.alpha * (1 - weight) + weight;
  const rgb = base.rgb.map(
    (channel) => (channel * base.alpha * (1 - weight) + toward * weight) / alpha,
  ) as Rgb;
  return { rgb, alpha };
}

afterEach(cleanup);

it("gives each grey pill at least 4.5:1 in every palette, scheme and row state", () => {
  render(
    <MemoryRouter>
      {PILL_ROWS.map(([, row]) => (
        <TaskRow key={row.id} task={row} onOpen={() => undefined} context={{ viewerId: ME }} />
      ))}
    </MemoryRouter>,
  );
  const below: string[] = [];
  for (const [testId] of PILL_ROWS) {
    const classes = screen.getByTestId(testId).className.split(/\s+/);
    for (const palette of themePalettes) {
      for (const mode of ["light", "dark"] as const) {
        const variables = appVariables(palette, mode);
        const page = resolveVariable(variables, "--background").rgb;
        const card = composite(resolveVariable(variables, "--card"), page);
        const muted = resolveVariable(variables, "--muted");
        // The row is bg-card and hover:bg-muted/40.
        const hovered = composite({ ...muted, alpha: muted.alpha * 0.4 }, card);
        for (const [rowState, row] of [
          ["resting", card],
          ["hovered", hovered],
        ] as const) {
          const fill = composite(declared(classColor(classes, "bg", mode), variables), row);
          const text = composite(declared(classColor(classes, "text", mode), variables), fill);
          const ratio = contrastRatio(text, fill);
          if (ratio < 4.5)
            below.push(`${testId} ${palette} ${mode} ${rowState} ${ratio.toFixed(2)}`);
        }
      }
    }
  }
  expect(below).toEqual([]);
});
