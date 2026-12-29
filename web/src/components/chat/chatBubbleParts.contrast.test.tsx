import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it } from "vitest";

import { BubbleView } from "@/components/chat/chatBubbleParts";
import { composite, contrastRatio, parseColor, type Rgb } from "@/lib/colorContrast";
import type { Bubble } from "@/lib/renderItems";
import { DEFAULT_PALETTE, PALETTES, type PaletteTokens } from "@/lib/themePalette";

// WCAG 1.4.3: normal-size text needs 4.5:1 against what's behind it.
const MIN_TEXT_CONTRAST = 4.5;

const createdAtS = 1_700_000_000;
const bubbles: Bubble[] = [
  {
    kind: "user",
    itemId: "contrast_user",
    content: [{ type: "input_text", text: "When is the launch?" }],
    createdAtS,
  },
  {
    kind: "assistant",
    responseId: "contrast_reply",
    stableId: "contrast_reply",
    lifecycle: "completed",
    error: null,
    items: [{ kind: "text", itemId: "contrast_text", text: "Next Tuesday.", final: true }],
    createdAtS,
  },
];

// The text colour classes a timestamp may use, and the palette token each one paints.
const TEXT_TOKENS: Record<string, keyof PaletteTokens> = {
  foreground: "foreground",
  "muted-foreground": "mutedForeground",
};

afterEach(cleanup);

/** The palette token and opacity (0–1) of the timestamp's text colour class. */
function timestampTextColor(bubble: Bubble): { token: keyof PaletteTokens; opacity: number } {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BubbleView bubble={bubble} isLastAssistant={false} />
    </QueryClientProvider>,
  );
  const classes = screen.getByTestId("message-timestamp").className.split(/\s+/);
  const match = classes
    .map((name) => /^text-(foreground|muted-foreground)(?:\/(\d+))?$/.exec(name))
    .find((result) => result !== null);
  if (!match) throw new Error(`timestamp has no known text colour class: ${classes.join(" ")}`);
  return {
    token: TEXT_TOKENS[match[1]],
    opacity: match[2] === undefined ? 1 : Number(match[2]) / 100,
  };
}

describe("message timestamp contrast", () => {
  const palette = PALETTES.find((candidate) => candidate.id === DEFAULT_PALETTE);
  if (!palette) throw new Error("default palette is missing");
  const cases = bubbles.flatMap((bubble) =>
    (["light", "dark"] as const).map((mode) => ({
      label: `${bubble.kind} ${palette.id} ${mode}`,
      bubble,
      tokens: palette.tokens[mode],
    })),
  );

  it.each(cases)("meets 4.5:1 on the page background ($label)", ({ label, bubble, tokens }) => {
    const { token, opacity } = timestampTextColor(bubble);
    const page: Rgb = parseColor(tokens.background).rgb;
    const color = parseColor(tokens[token]);
    const text = composite({ rgb: color.rgb, alpha: color.alpha * opacity }, page);
    expect(contrastRatio(text, page), label).toBeGreaterThanOrEqual(MIN_TEXT_CONTRAST);
  });
});
