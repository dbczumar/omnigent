import { expect, it } from "vitest";

import { parseColor } from "./colorContrast";

it.each([
  ["#0000000f", [0, 0, 0], 15 / 255],
  ["#f008", [255, 0, 0], 136 / 255],
  ["#71717a", [113, 113, 122], 1],
])("parses the hex colour %s with its alpha", (value, rgb, alpha) => {
  const parsed = parseColor(value);
  expect(parsed.rgb).toEqual(rgb);
  expect(parsed.alpha).toBeCloseTo(alpha);
});
