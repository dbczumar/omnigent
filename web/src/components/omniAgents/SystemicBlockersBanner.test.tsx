import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeSystemicBanner, type SystemicBlockerGroup } from "@/lib/needsYouApi";
import { SystemicBlockersBanner } from "./SystemicBlockersBanner";

const budget: SystemicBlockerGroup = {
  id: "blk-budget",
  kind: "spend_limit",
  title: "Spend limit reached",
  detail: "Raise the limit to continue.",
  affected_task_ids: ["t1", "t2", "t3"],
  affected_count: 3,
  action_label: "Unblock & resume all (3)",
  action_url: null,
  can_bulk_unblock: true,
};

describe("SystemicBlockersBanner", () => {
  it("renders nothing without blockers", () => {
    const { container } = render(<SystemicBlockersBanner blockers={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("never renders zero-paused banners", () => {
    const zeroPaused: SystemicBlockerGroup = {
      ...budget,
      id: "budget:agent:empty",
      affected_task_ids: [],
      affected_count: 0,
      action_label: "Unblock & resume all (0)",
    };
    const { container } = render(<SystemicBlockersBanner blockers={[zeroPaused]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the title, affected count and detail", () => {
    render(<SystemicBlockersBanner blockers={[budget]} />);
    expect(screen.getByRole("heading", { name: "Spend limit reached" })).toBeInTheDocument();
    expect(screen.getByText("3 tasks paused")).toBeInTheDocument();
    expect(screen.getByText("Raise the limit to continue.")).toBeInTheDocument();
  });

  it("resumes every affected task with one click", async () => {
    const onUnblock = vi.fn().mockResolvedValue({ resumed_count: 3 });
    render(<SystemicBlockersBanner blockers={[budget]} onUnblock={onUnblock} />);

    fireEvent.click(screen.getByRole("button", { name: "Unblock & resume all (3)" }));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Resumed 3 tasks."));
    expect(onUnblock).toHaveBeenCalledWith(budget);
    expect(onUnblock).toHaveBeenCalledTimes(1);
  });

  it("shows a loading label while resuming and an error when it fails", async () => {
    let reject: (err: Error) => void = () => {};
    const onUnblock = vi.fn(
      () =>
        new Promise<never>((_resolve, rej) => {
          reject = rej;
        }),
    );
    render(<SystemicBlockersBanner blockers={[budget]} onUnblock={onUnblock} />);

    fireEvent.click(screen.getByRole("button", { name: "Unblock & resume all (3)" }));
    expect(screen.getByRole("button", { name: "Resuming…" })).toBeDisabled();

    reject(new Error("Server busy"));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Could not resume blocked tasks. Please try again.",
      ),
    );
    expect(screen.getByRole("button", { name: "Unblock & resume all (3)" })).toBeEnabled();
  });

  it("links to the in-app fix when the blocker has an action URL", () => {
    const signIn: SystemicBlockerGroup = {
      ...budget,
      id: "blk-signin",
      kind: "broken_connector",
      title: "Sign-in required to continue",
      action_label: "Sign in",
      action_url: "/settings/integrations",
      can_bulk_unblock: false,
    };
    render(<SystemicBlockersBanner blockers={[signIn]} />);
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("prefixes relative in-app action URLs with the deployment base path", () => {
    const previous = window.__OMNIGENT_BASE_PATH__;
    window.__OMNIGENT_BASE_PATH__ = "/omni";
    try {
      const signIn = normalizeSystemicBanner({
        group_key: "auth:alice",
        title: "Sign-in required to continue",
        message: "Sign-in or service access expired. Sign in through Settings.",
        affected_task_ids: ["t1", "t2"],
        affected_count: 2,
        action_kind: "reauthenticate",
        notice_kind: "auth_expired",
        action_label: "Sign in",
        action_url: "/settings/integrations",
      });
      render(<SystemicBlockersBanner blockers={[signIn]} />);
      expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute(
        "href",
        "/omni/settings/integrations",
      );
      expect(
        screen.getByText("Sign-in or service access expired. Sign in through Settings."),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Unblock & resume all (2)" })).toBeInTheDocument();
    } finally {
      window.__OMNIGENT_BASE_PATH__ = previous;
    }
  });
});
