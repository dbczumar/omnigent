import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { SystemicBlockerGroup } from "@/lib/needsYouApi";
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
      title: "Connector signed out",
      action_label: "Sign in again",
      action_url: "/settings/connectors",
      can_bulk_unblock: false,
    };
    render(<SystemicBlockersBanner blockers={[signIn]} />);
    expect(screen.getByRole("link", { name: "Sign in again" })).toHaveAttribute(
      "href",
      "/settings/connectors",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });
});
