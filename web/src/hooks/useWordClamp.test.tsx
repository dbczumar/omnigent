import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useWordClamp } from "./useWordClamp";

// jsdom lays nothing out, so each element is a 20-character line and wider text overflows it.
// A `contents` element has no box, as in a browser, so it never reports an overflow.
const CHAR_PX = 5;
const LINE_PX = 100;
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("contents") ? 0 : LINE_PX;
  });
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("contents") ? 0 : (this.textContent ?? "").length * CHAR_PX;
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Clamped({ text, enabled }: { text: string; enabled?: boolean }) {
  const { ref, shown, cut } = useWordClamp<HTMLParagraphElement>(text, { enabled });
  return (
    <p ref={ref} data-testid="clamped" data-cut={cut} className="truncate">
      {shown}
    </p>
  );
}

/** A renderer that owns the clamped element and wraps it in a box-less `contents` div. */
function Rendered({ text }: { text: string }) {
  const { ref, shown } = useWordClamp<HTMLDivElement>(text, {
    measure: (host) => host.querySelector<HTMLElement>(".truncate"),
  });
  return (
    <div ref={ref}>
      <div className="contents">
        <div data-testid="rendered" className="truncate">
          {shown}
        </div>
      </div>
    </div>
  );
}

it("cuts text that overflows its clamp after the last whole word, with an ellipsis", () => {
  render(<Clamped text="alpha beta gamma delta epsilon" />);
  const clamped = screen.getByTestId("clamped");
  expect(clamped).toHaveTextContent(/^alpha beta gamma…$/);
  expect(clamped).toHaveAttribute("data-cut", "true");
});

it("drops trailing punctuation before the ellipsis", () => {
  render(<Clamped text="alpha beta, gammadelta epsilon" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^alpha beta…$/);
});

it("never cuts inside a code span, bold or link, which would show their syntax", () => {
  const { rerender } = render(<Clamped text="see `run the long tests` now" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^see…$/);
  rerender(<Clamped text="see [the long label](x) now please" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^see…$/);
});

it("leaves text that fits, and text whose first word alone overflows, to the element", () => {
  const { rerender } = render(<Clamped text="alpha beta" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^alpha beta$/);
  expect(screen.getByTestId("clamped")).toHaveAttribute("data-cut", "false");
  rerender(<Clamped text="supercalifragilisticexpialidocious and more" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(
    /^supercalifragilisticexpialidocious and more$/,
  );
});

it("shows the whole text when off, and cuts again once back on", () => {
  const { rerender } = render(<Clamped text="alpha beta gamma delta epsilon" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^alpha beta gamma…$/);
  rerender(<Clamped text="alpha beta gamma delta epsilon" enabled={false} />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^alpha beta gamma delta epsilon$/);
  rerender(<Clamped text="one two three four five six seven" />);
  expect(screen.getByTestId("clamped")).toHaveTextContent(/^one two three four…$/);
});

it("measures the element a renderer clamps, not its box-less wrapper", () => {
  render(<Rendered text="alpha beta gamma delta epsilon" />);
  expect(screen.getByTestId("rendered")).toHaveTextContent(/^alpha beta gamma…$/);
});

it("leaves no measuring copy behind", () => {
  const { container } = render(<Clamped text="alpha beta gamma delta epsilon" />);
  expect(container.querySelectorAll("p")).toHaveLength(1);
});
