import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { FactoryLeadPortrait } from "./FactorySessionIdentity";

afterEach(cleanup);

it("draws an agent's round orb below the header, fading into the page, with its badge", () => {
  const { container } = render(
    <FactoryLeadPortrait
      name="Chad"
      agentName="claude-native-ui"
      harness="claude"
      round
      avatar={<span data-testid="agent-avatar" />}
    />,
  );
  const anchor = container.querySelector("[data-factory-lead-avatar]");
  expect(anchor).toHaveAttribute("data-factory-lead-avatar", "round");
  // Below the header edge, not straddling it.
  expect(anchor).toHaveClass("top-full", "mt-3");
  expect(anchor).not.toHaveClass("-translate-y-1/2");
  const orb = screen.getByRole("img", { name: "Chad agent" });
  expect(orb).toHaveClass("rounded-full", "size-[72px]");
  expect(orb.className).toContain("radial-gradient");
  expect(orb.className).not.toContain("border");
  expect(screen.getByTestId("agent-avatar")).toBeInTheDocument();
  expect(orb.querySelector(":scope > span.rounded-full")).not.toBeNull();
});

it("keeps the Lead's tile straddling the header edge", () => {
  const { container } = render(<FactoryLeadPortrait name="Otto" harness="claude" />);
  const anchor = container.querySelector("[data-factory-lead-avatar]");
  expect(anchor).toHaveAttribute("data-factory-lead-avatar", "");
  expect(anchor).toHaveClass("-translate-y-1/2");
  expect(screen.getByRole("img", { name: "Otto agent" })).toHaveClass("rounded-xl", "size-12");
});
