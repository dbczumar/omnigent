import { describe, expect, it } from "vitest";

import { composite, contrastRatio, type ParsedColor, type Rgb } from "@/lib/colorContrast";
import { themePalettes } from "@/lib/themePalette";
import { appVariables, declarationsOf, resolveVariable } from "@/test/themeVariables";

import {
  SPACE_DESIGN_KIT_CSS,
  SPACE_KIT_CONTRAST_PAIRS,
  SPACE_THEME_TOKEN_NAMES,
  SPACE_THEME_TOKEN_SOURCES,
  readSpaceTheme,
  type SpaceThemeSource,
} from "./spaceDesignKit";

/** The colour a text token paints on its background: its alpha composited over the opaque background. */
function paintedOn(foreground: ParsedColor, background: Rgb): Rgb {
  return composite(foreground, background);
}

function fakeSource(options: {
  dark: boolean;
  variables?: Record<string, string>;
  rootFontSize?: string;
  textFontSize?: string;
  textFontFamily?: string;
}): SpaceThemeSource {
  const variables = options.variables ?? {};
  const root = { name: "root" };
  const text = { name: "text" };
  return {
    root,
    dark: options.dark,
    text,
    computed: (element) => {
      const isRoot = element === root;
      const isText = element === text;
      return {
        getPropertyValue: (name: string) => (isRoot ? (variables[name] ?? "") : ""),
        // The document keeps its own size for the layout grid; the app's text size is on the text element.
        fontSize: isRoot
          ? (options.rootFontSize ?? "16px")
          : isText
            ? (options.textFontSize ?? "14px")
            : "",
        fontFamily: isText ? (options.textFontFamily ?? "system-ui, sans-serif") : "",
      };
    },
  };
}

/**
 * Pairs below their minimum in a built-in palette, keyed by `palette mode`. The kit uses the palette's
 * own colours unchanged, so these stay below until the palette changes. The default palette has none.
 */
const KNOWN_BELOW_MINIMUM: Record<string, string[]> = {
  "catppuccin light": ["--omni-text-muted on --omni-bg"],
  "catppuccin dark": ["--omni-danger on --omni-surface"],
  "dracula dark": [
    "--omni-danger on --omni-bg",
    "--omni-danger on --omni-surface",
    "--omni-on-danger on --omni-danger",
  ],
  "gruvbox light": ["--omni-text-muted on --omni-bg"],
  "gruvbox dark": [
    "--omni-danger on --omni-bg",
    "--omni-danger on --omni-surface",
    "--omni-on-danger on --omni-danger",
  ],
  "solarized light": [
    "--omni-danger on --omni-surface",
    "--omni-text on --omni-bg",
    "--omni-text on --omni-hover",
    "--omni-text on --omni-surface",
    "--omni-text on --omni-surface-inset",
    "--omni-text-muted on --omni-surface",
  ],
  "solarized dark": [
    "--omni-danger on --omni-bg",
    "--omni-danger on --omni-surface",
    "--omni-on-danger on --omni-danger",
    "--omni-text on --omni-hover",
    "--omni-text on --omni-surface",
    "--omni-text on --omni-surface-inset",
  ],
  "nord light": ["--omni-danger on --omni-surface"],
  "nord dark": [
    "--omni-danger on --omni-bg",
    "--omni-danger on --omni-surface",
    "--omni-on-danger on --omni-danger",
  ],
};

describe("readSpaceTheme", () => {
  it("takes each token from the app variable it names, in the scheme the page is in", () => {
    const theme = readSpaceTheme(
      fakeSource({
        dark: true,
        variables: {
          "--background": " #0e0b19 ",
          "--primary-cta": "#e8ecf0",
          "--radius": "0.5rem",
        },
        textFontFamily: "Inter, sans-serif",
        textFontSize: "14px",
        rootFontSize: "16px",
      }),
    );
    expect(theme).toEqual({
      colorScheme: "dark",
      tokens: {
        "--omni-bg": "#0e0b19",
        "--omni-on-danger": "#0e0b19",
        "--omni-action": "#e8ecf0",
        "--omni-radius": "0.5rem",
        "--omni-font": "Inter, sans-serif",
        "--omni-ui-font-size": "14px",
      },
    });
  });

  it("leaves out a token whose app variable is empty, so the kit's fallback applies", () => {
    const theme = readSpaceTheme(fakeSource({ dark: false }));
    expect(theme.colorScheme).toBe("light");
    expect(theme.tokens).not.toHaveProperty("--omni-bg");
    expect(theme.tokens).toHaveProperty("--omni-font");
  });
});

describe("design kit", () => {
  it("declares a fallback for every token the host sends", () => {
    const fallbacks = declarationsOf(SPACE_DESIGN_KIT_CSS, ":root").map(([name]) => name);
    expect([...new Set(fallbacks)].sort()).toEqual([...SPACE_THEME_TOKEN_NAMES].sort());
  });

  it.each(themePalettes)(
    "names only app variables that exist in %s, in both schemes",
    (palette) => {
      for (const mode of ["light", "dark"] as const) {
        const variables = appVariables(palette, mode);
        for (const [token, appVariable] of Object.entries(SPACE_THEME_TOKEN_SOURCES)) {
          expect(
            variables.has(appVariable),
            `${token} <- ${appVariable} in ${palette} ${mode}`,
          ).toBe(true);
        }
      }
    },
  );

  // The kit uses each palette's own colours, so some pairs fall below their minimum in other palettes.
  // The check fails on a new shortfall and on an entry that no longer falls short.
  it.each(
    themePalettes.flatMap((palette) =>
      (["light", "dark"] as const).map((mode) => [palette, mode] as const),
    ),
  )("meets the contrast each kit pair needs in %s %s", (palette, mode) => {
    const variables = appVariables(palette, mode);
    const below: string[] = [];
    for (const pair of SPACE_KIT_CONTRAST_PAIRS) {
      const background = resolveVariable(variables, SPACE_THEME_TOKEN_SOURCES[pair.background]).rgb;
      const text = paintedOn(
        resolveVariable(variables, SPACE_THEME_TOKEN_SOURCES[pair.text]),
        background,
      );
      const ratio = contrastRatio(text, background);
      expect(Number.isFinite(ratio), `${pair.text} on ${pair.background}`).toBe(true);
      if (ratio < pair.minimum) below.push(`${pair.text} on ${pair.background}`);
    }
    expect(below.sort()).toEqual((KNOWN_BELOW_MINIMUM[`${palette} ${mode}`] ?? []).slice().sort());
  });

  // A working row (a pending add or action) is text, not a control, so it shows no hover fill. Its
  // muted text on that fill would be 4.29:1 in the default light palette, below the 4.5:1 it needs.
  it("paints no hover fill on working rows", () => {
    const hoverFills = [...SPACE_DESIGN_KIT_CSS.matchAll(/([^{}]+)\{([^}]*)\}/g)]
      .filter(([, selector, body]) => selector.includes(":hover") && /background\s*:/.test(body))
      .map(([, selector]) => selector.trim());
    expect(hoverFills).toContain(".omni-row:not(.omni-working):hover");
    for (const selector of hoverFills) {
      if (selector.includes(".omni-row")) expect(selector).toContain(":not(.omni-working)");
    }
  });

  // The hover fill mixes 12% of the text colour into the fill (see the kit's `:hover` rules).
  it.each(["light", "dark"] as const)(
    "keeps filled-control text readable on its hover fill in the default palette, %s",
    (mode) => {
      const variables = appVariables("omni", mode);
      const text = resolveVariable(variables, "--foreground").rgb;
      for (const [fillToken, onToken] of [
        ["--omni-action", "--omni-on-action"],
        ["--omni-danger", "--omni-on-danger"],
      ] as const) {
        const fill = resolveVariable(variables, SPACE_THEME_TOKEN_SOURCES[fillToken]).rgb;
        const on = resolveVariable(variables, SPACE_THEME_TOKEN_SOURCES[onToken]).rgb;
        const hover = fill.map((channel, index) => channel * 0.88 + text[index] * 0.12) as Rgb;
        expect(contrastRatio(on, hover), `${fillToken} hover in ${mode}`).toBeGreaterThanOrEqual(
          4.5,
        );
      }
    },
  );
});
