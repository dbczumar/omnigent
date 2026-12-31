// The composer's workspace strip (working directory, branch) shows muted text on its own tinted
// fill, which is darker than the page. That text needs 4.5:1 in every palette and scheme, on the
// session composer's strip and on the home composer's strip.

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import {
  composite,
  contrastRatio,
  parseColor,
  type ParsedColor,
  type Rgb,
} from "@/lib/colorContrast";
import { themePalettes, type ThemePalette } from "@/lib/themePalette";

import { ComposerWorkspaceBar } from "./ComposerControls";
import { ComposerWorkspaceStatus } from "./ComposerWorkspaceStatus";

afterEach(cleanup);

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const APP_CSS = readFileSync(resolve(WEB_ROOT, "src/index.css"), "utf8");
const PALETTE_CSS = readFileSync(resolve(WEB_ROOT, "src/themePalettes.generated.css"), "utf8");
const HOME_CSS = readFileSync(
  resolve(WEB_ROOT, "src/shell/newSessionHome/newSessionHome.css"),
  "utf8",
);

type Mode = "light" | "dark";
type Variables = Map<string, string>;

/** The custom properties of every top-level block with exactly this selector, in source order. */
function declarationsOf(css: string, selector: string): [string, string][] {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\:]/g, "\\$&");
  const block = new RegExp(`^${escaped}\\s*\\{([^}]*)\\}`, "gm");
  const declarations: [string, string][] = [];
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
  for (const match of withoutComments.matchAll(block)) {
    for (const part of match[1].split(";")) {
      const separator = part.indexOf(":");
      if (separator === -1) continue;
      const name = part.slice(0, separator).trim();
      if (name.startsWith("--")) declarations.push([name, part.slice(separator + 1).trim()]);
    }
  }
  return declarations;
}

function paletteSelector(palette: ThemePalette, mode: Mode): string {
  if (palette === "omni") {
    return mode === "light" ? ":root:not(.dark):not([data-theme])" : ".dark:not([data-theme])";
  }
  return mode === "light"
    ? `:root:not(.dark)[data-theme="${palette}"]`
    : `.dark[data-theme="${palette}"]`;
}

/** The variables on the document root for one palette and scheme, in cascade order. */
function rootVariables(palette: ThemePalette, mode: Mode): Variables {
  const layers: [string, string][] = [[APP_CSS, ":root"]];
  if (mode === "dark") layers.push([APP_CSS, ".dark"]);
  layers.push([PALETTE_CSS, paletteSelector(palette, mode)]);
  const variables: Variables = new Map();
  for (const [css, selector] of layers) {
    for (const [name, value] of declarationsOf(css, selector)) variables.set(name, value);
  }
  return variables;
}

/**
 * Variables as seen on a descendant: each layer's values are resolved against the parent's
 * (custom properties compute on the element that declares them), then shadow the parent's.
 */
function descend(parent: Variables, layers: [string, string][]): Variables {
  const child = new Map(parent);
  for (const [css, selector] of layers) {
    for (const [name, value] of declarationsOf(css, selector)) {
      let color: ParsedColor;
      try {
        color = resolveValue(parent, value);
      } catch {
        continue; // Not a colour this test reads (lengths, gradients, relative colours).
      }
      child.set(name, serialize(color));
    }
  }
  return child;
}

function serialize({ rgb, alpha }: ParsedColor): string {
  return `rgb(${rgb.join(" ")} / ${alpha})`;
}

/** Parses a colour value, following `var()` and `color-mix(in srgb, ...)`. */
function resolveValue(variables: Variables, value: string, depth = 0): ParsedColor {
  if (depth > 12) throw new Error(`too deep: ${value}`);
  const trimmed = value.trim();
  const reference = /^var\((--[\w-]+)\)$/.exec(trimmed);
  if (reference) {
    const next = variables.get(reference[1]);
    if (next === undefined) throw new Error(`${reference[1]} is not defined`);
    return resolveValue(variables, next, depth + 1);
  }
  const mix = /^color-mix\(in srgb,\s*(.*)\)$/.exec(trimmed);
  if (mix) return mixSrgb(variables, splitTopLevel(mix[1]), depth);
  if (trimmed === "black") return { rgb: [0, 0, 0], alpha: 1 };
  if (trimmed === "white") return { rgb: [255, 255, 255], alpha: 1 };
  if (trimmed === "transparent") return { rgb: [0, 0, 0], alpha: 0 };
  return parseColor(trimmed);
}

function splitTopLevel(list: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let start = 0;
  for (let index = 0; index < list.length; index++) {
    if (list[index] === "(") depth++;
    else if (list[index] === ")") depth--;
    else if (list[index] === "," && depth === 0) {
      parts.push(list.slice(start, index));
      start = index + 1;
    }
  }
  parts.push(list.slice(start));
  return parts.map((part) => part.trim());
}

// CSS Color 5 color-mix in sRGB with premultiplied alpha.
function mixSrgb(variables: Variables, [first, second]: string[], depth: number): ParsedColor {
  const component = (part: string) => {
    const percent = /\s+(\d+(?:\.\d+)?)%$/.exec(part);
    const color = percent ? part.slice(0, percent.index) : part;
    return {
      color: resolveValue(variables, color, depth + 1),
      weight: percent ? Number(percent[1]) / 100 : null,
    };
  };
  const a = component(first);
  const b = component(second);
  const weightA = a.weight ?? (b.weight === null ? 0.5 : 1 - b.weight);
  const weightB = b.weight ?? 1 - weightA;
  const alpha = a.color.alpha * weightA + b.color.alpha * weightB;
  const rgb = a.color.rgb.map((channel, index) =>
    alpha === 0
      ? 0
      : (channel * a.color.alpha * weightA + b.color.rgb[index] * b.color.alpha * weightB) / alpha,
  ) as Rgb;
  return { rgb, alpha };
}

function opaque(color: ParsedColor, under: Rgb): Rgb {
  return composite(color, under);
}

/** The strip's fill and its muted text colour, painted over the page background. */
function stripColors(
  palette: ThemePalette,
  mode: Mode,
  strip: "session" | "home" | "home-project",
): { text: Rgb; fill: Rgb } {
  const root = rootVariables(palette, mode);
  const page = resolveValue(root, "var(--background)").rgb;
  let variables = root;
  let fillValue = "var(--composer-header-bg)";
  if (strip !== "session") {
    const home: [string, string][] = [[HOME_CSS, ".new-session-home"]];
    if (mode === "dark") home.push([HOME_CSS, ".dark .new-session-home"]);
    variables = descend(variables, home);
    fillValue =
      strip === "home"
        ? "var(--home-tray-bg)"
        : "color-mix(in srgb, var(--primary) 4%, var(--home-tray-bg))";
  }
  const bar: [string, string][] = [[APP_CSS, ".composer-context-bar"]];
  if (mode === "dark") bar.push([APP_CSS, ".dark .composer-context-bar"]);
  const fill = opaque(resolveValue(variables, fillValue), page);
  const inBar = descend(variables, bar);
  return { text: opaque(resolveValue(inBar, "var(--muted-foreground)"), fill), fill };
}

describe("composer workspace strip text contrast", () => {
  it("draws the working-directory and branch labels in the strip's muted text colour", () => {
    render(
      <ComposerWorkspaceBar>
        <ComposerWorkspaceStatus
          workspacePath="/home/example/project"
          worktreePath={null}
          isWorktree={false}
          branch="main"
          branchState="branch"
          creationBranch={null}
          showWorktree
        />
      </ComposerWorkspaceBar>,
    );
    for (const testId of ["composer-workspace-dir", "composer-git-branch"]) {
      const chip = screen.getByTestId(testId);
      // The contrast below is measured for muted text inside the strip's own colour scope.
      expect(chip.closest(".composer-context-bar")).not.toBeNull();
      expect(chip).toHaveClass("text-muted-foreground");
    }
  });

  const cases = themePalettes.flatMap((palette) =>
    (["light", "dark"] as const).flatMap((mode) =>
      (["session", "home", "home-project"] as const).map(
        (strip) => [palette, mode, strip] as const,
      ),
    ),
  );

  it.each(cases)("%s %s %s strip: muted text reaches 4.5:1", (palette, mode, strip) => {
    const { text, fill } = stripColors(palette, mode, strip);
    expect(contrastRatio(text, fill)).toBeGreaterThanOrEqual(4.5);
  });
});
