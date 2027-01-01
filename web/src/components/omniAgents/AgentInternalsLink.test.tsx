import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AgentInternalsLink } from "./AgentInternalsLink";

afterEach(cleanup);

describe("AgentInternalsLink", () => {
  it("renders nothing for non-Managers (editors, viewers, or unspecified access)", () => {
    const { container: editorContainer } = render(
      <AgentInternalsLink agent={{ access: "editor" }} href="/agents/a1/internals" />,
    );
    expect(editorContainer).toBeEmptyDOMElement();

    const { container: viewerContainer } = render(
      <AgentInternalsLink agent={{ access: "viewer" }} href="/agents/a1/internals" />,
    );
    expect(viewerContainer).toBeEmptyDOMElement();

    const { container: defaultContainer } = render(
      <AgentInternalsLink href="/agents/a1/internals" />,
    );
    expect(defaultContainer).toBeEmptyDOMElement();
  });

  it("renders the Open internals link with a 44px phone touch target for Managers", () => {
    render(<AgentInternalsLink agent={{ access: "manager" }} href="/agents/a1/internals" />);

    const link = screen.getByRole("link", { name: "Open internals" });
    expect(link).toHaveAttribute("href", "/agents/a1/internals");
    expect(link.className).toContain("min-h-[44px]");
    expect(link.className).toContain("mobile-touch-target");
  });

  it("keeps internals content hidden by default and reveals it on Manager click", () => {
    const onOpen = vi.fn();
    render(
      <AgentInternalsLink agent={{ access: "owner" }} onOpen={onOpen}>
        <p>Runtime diagnostics</p>
      </AgentInternalsLink>,
    );

    const toggle = screen.getByRole("button", { name: "Open internals" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle.className).toContain("min-h-[44px]");
    expect(screen.queryByTestId("agent-internals-panel")).toBeNull();
    expect(screen.queryByText("Runtime diagnostics")).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("agent-internals-panel")).toHaveTextContent("Runtime diagnostics");
    expect(onOpen).toHaveBeenCalledTimes(1);

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByTestId("agent-internals-panel")).toBeNull();
  });

  it("respects explicit isManager=false even for an owner agent", () => {
    const { container } = render(
      <AgentInternalsLink agent={{ access: "owner" }} isManager={false} onOpen={() => {}} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
