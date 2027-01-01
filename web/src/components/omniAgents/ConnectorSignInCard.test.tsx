import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConnectorSignInCard } from "./ConnectorSignInCard";

afterEach(cleanup);

describe("ConnectorSignInCard", () => {
  it("renders a one-click in-app sign-in link with a 44px phone touch target and no CLI/SSH text", () => {
    render(
      <ConnectorSignInCard
        connectorName="GitHub"
        description="Sign in once so your agent can read pull requests."
        signInUrl="/auth/connectors/github"
      />,
    );

    const card = screen.getByTestId("connector-signin-card");
    const link = screen.getByRole("link", { name: "Sign in to GitHub" });
    expect(link).toHaveAttribute("href", "/auth/connectors/github");
    expect(link.className).toContain("min-h-[44px]");
    expect(link.className).toContain("mobile-touch-target");
    expect(card.textContent).not.toMatch(/\b(ssh|cli|curl|terminal)\b/i);
  });

  it("triggers one-click callback sign-in and recovers cleanly on error", async () => {
    let rejectSignIn: (err: Error) => void = () => {};
    const onSignIn = vi.fn(
      () =>
        new Promise<void>((_resolve, reject) => {
          rejectSignIn = reject;
        }),
    );

    render(<ConnectorSignInCard connectorName="Calendar" onSignIn={onSignIn} />);

    const button = screen.getByRole("button", { name: "Sign in to Calendar" });
    expect(button.className).toContain("min-h-[44px]");
    fireEvent.click(button);

    expect(screen.getByRole("button", { name: "Signing in…" })).toBeDisabled();
    expect(onSignIn).toHaveBeenCalledTimes(1);

    rejectSignIn(new Error("network"));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Could not start Calendar sign-in. Please try again.",
      ),
    );
    expect(screen.getByRole("button", { name: "Sign in to Calendar" })).toBeEnabled();
  });

  it("renders a single calm missing-connector setup notice without CLI instructions", () => {
    render(
      <ConnectorSignInCard connectorName="Mail" state="missing" setupUrl="/settings/connectors" />,
    );

    const notice = screen.getByTestId("connector-missing-notice");
    expect(notice).toHaveTextContent("Mail not set up");
    expect(notice).toHaveTextContent("not set up for this workspace yet");
    expect(notice.textContent).not.toMatch(/\b(ssh|cli|curl|terminal)\b/i);
    const setupLink = screen.getByRole("link", { name: "Open connector settings" });
    expect(setupLink).toHaveAttribute("href", "/settings/connectors");
    expect(setupLink.className).toContain("min-h-[44px]");
  });

  it("renders the connected state with the account label", () => {
    render(
      <ConnectorSignInCard
        connectorName="GitHub"
        state="connected"
        accountLabel="Signed in as @alex"
      />,
    );

    expect(screen.getByTestId("connector-connected-card")).toHaveTextContent("GitHub connected");
    expect(screen.getByText("Signed in as @alex")).toBeInTheDocument();
  });
});
