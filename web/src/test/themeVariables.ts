// Reads the app's theme variables for one palette and scheme from its CSS, for contrast tests.

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { parseColor, type ParsedColor } from "@/lib/colorContrast";
import type { ThemePalette } from "@/lib/themePalette";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
export const APP_CSS = readFileSync(resolve(WEB_ROOT, "src/index.css"), "utf8");
export const PALETTE_CSS = readFileSync(
  resolve(WEB_ROOT, "src/themePalettes.generated.css"),
  "utf8",
);

export type Mode = "light" | "dark";

/** The declarations of every top-level block with this selector, in source order. */
export function declarationsOf(css: string, selector: string): [string, string][] {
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

/** The selector the generated palette CSS uses for one palette and scheme. */
export function paletteSelector(palette: ThemePalette, mode: Mode): string {
  if (palette === "omni") {
    return mode === "light" ? ":root:not(.dark):not([data-theme])" : ".dark:not([data-theme])";
  }
  return mode === "light"
    ? `:root:not(.dark)[data-theme="${palette}"]`
    : `.dark[data-theme="${palette}"]`;
}

/**
 * The app's variables for one palette and scheme, in cascade order: index.css `:root`, index.css
 * `.dark` (dark only), then the palette rules that override them.
 */
export function appVariables(palette: ThemePalette, mode: Mode): Map<string, string> {
  const layers: [string, string][] = [[APP_CSS, ":root"]];
  if (mode === "dark") layers.push([APP_CSS, ".dark"]);
  layers.push([PALETTE_CSS, paletteSelector(palette, mode)]);
  const variables = new Map<string, string>();
  for (const [css, selector] of layers) {
    for (const [name, value] of declarationsOf(css, selector)) variables.set(name, value);
  }
  return variables;
}

/** A variable's colour, following `var()` references within the same scheme. */
export function resolveVariable(
  variables: Map<string, string>,
  name: string,
  depth = 0,
): ParsedColor {
  const value = variables.get(name);
  if (value === undefined) throw new Error(`${name} is not defined for this palette and scheme`);
  const reference = /^var\((--[\w-]+)\)$/.exec(value);
  if (reference && depth < 8) return resolveVariable(variables, reference[1], depth + 1);
  return parseColor(value);
}
