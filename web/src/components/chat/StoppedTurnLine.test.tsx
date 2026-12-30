import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { isInterruptMarkerContent } from "@/lib/systemMessage";
import { StoppedTurnContinueProvider, StoppedTurnLine } from "./StoppedTurnLine";

describe("StoppedTurnLine", () => {
  it("offers Continue only on the stop the transcript allows", () => {
    const onContinue = vi.fn(() => Promise.resolve());
    render(
      <StoppedTurnContinueProvider value={{ itemId: "latest", onContinue }}>
        <StoppedTurnLine itemId="older" />
        <StoppedTurnLine itemId="latest" />
      </StoppedTurnContinueProvider>,
    );
    const lines = screen.getAllByTestId("turn-stopped-by-you");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toHaveTextContent(/^Stopped$/);
    expect(lines[1]).toHaveTextContent("Stopped·Continue");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(onContinue).toHaveBeenCalledTimes(1);
  });

  it("stays a plain line without a provider", () => {
    render(<StoppedTurnLine itemId="latest" />);
    expect(screen.getByTestId("turn-stopped-by-you")).toHaveTextContent(/^Stopped$/);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows why Continue failed and lets it be tried again", async () => {
    const onContinue = vi.fn(() => Promise.reject(new Error("The agent is offline.")));
    render(
      <StoppedTurnContinueProvider value={{ itemId: "latest", onContinue }}>
        <StoppedTurnLine itemId="latest" />
      </StoppedTurnContinueProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The agent is offline.");
    expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled();
  });
});

describe("isInterruptMarkerContent", () => {
  it.each([
    "[System: interrupted]\nThe user interrupted the previous turn.",
    "[Request interrupted by user]",
    "[Request interrupted by user for tool use]",
  ])("recognizes %j", (text) => {
    expect(isInterruptMarkerContent([{ type: "input_text", text }])).toBe(true);
  });

  it.each(["[System: task completed]", "Please stop.", "[Request interrupted by user?]"])(
    "ignores %j",
    (text) => {
      expect(isInterruptMarkerContent([{ type: "input_text", text }])).toBe(false);
    },
  );
});
