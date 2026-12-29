import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LaneTabs } from "./LaneTabs";

const LANES = [
  { id: "open", label: "To do", count: 11 },
  { id: "working", label: "In progress", count: 0 },
  { id: "review", label: "In review", count: 0 },
  { id: "done", label: "Done", count: 1 },
];

function scrollStrip(strip: HTMLElement, { left, width, content }: Record<string, number>) {
  Object.defineProperty(strip, "clientWidth", { configurable: true, value: width });
  Object.defineProperty(strip, "scrollWidth", { configurable: true, value: content });
  strip.scrollLeft = left;
  fireEvent.scroll(strip);
}

it("fades the strip's edge that hides tabs, so a phone shows it scrolls", () => {
  render(
    <LaneTabs
      lanes={LANES}
      value="open"
      onValueChange={() => {}}
      renderLane={(lane) => lane}
      componentId="test.lane_tabs"
      testIdPrefix="lane-"
    />,
  );
  expect(screen.queryByTestId("lane-tabs-more-end")).toBeNull();
  const strip = screen.getByRole("tablist", { name: "Lanes" }).parentElement!;

  scrollStrip(strip, { left: 0, width: 390, content: 560 });
  expect(screen.getByTestId("lane-tabs-more-end")).toBeInTheDocument();
  expect(screen.queryByTestId("lane-tabs-more-start")).toBeNull();

  scrollStrip(strip, { left: 170, width: 390, content: 560 });
  expect(screen.getByTestId("lane-tabs-more-start")).toBeInTheDocument();
  expect(screen.queryByTestId("lane-tabs-more-end")).toBeNull();

  scrollStrip(strip, { left: 0, width: 600, content: 600 });
  expect(screen.queryByTestId("lane-tabs-more-start")).toBeNull();
  expect(screen.queryByTestId("lane-tabs-more-end")).toBeNull();
});
