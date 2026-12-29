import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MandateRevision } from "@/lib/factoryApi";
import { MandateHistory, revisionAuthor } from "./MandateHistory";

const NOW = Math.floor(Date.now() / 1000);

function revision(id: string, text: string, rest: Partial<MandateRevision> = {}): MandateRevision {
  return {
    id,
    text,
    at: NOW - 60,
    via: "session",
    user_id: null,
    session_id: "s1",
    role: null,
    restored_from: null,
    ...rest,
  };
}

// Newest first, as the server lists them.
const REVISIONS = [
  revision("r3", "Help with releases and on-call.", { role: "Lead" }),
  revision("r2", "Help with releases.", { via: "person", user_id: "alice@example.com" }),
  revision("r1", "", { via: "baseline" }),
];

afterEach(cleanup);

describe("mandate change history", () => {
  it("names who made each change", () => {
    expect(revisionAuthor(REVISIONS[0])).toBe("The agent (Lead)");
    expect(revisionAuthor(revision("x", "", { role: null }))).toBe("The agent");
    expect(revisionAuthor(REVISIONS[1])).toBe("alice@example.com");
    expect(revisionAuthor(revision("x", "", { via: "restore", user_id: "bob@example.com" }))).toBe(
      "Restored by bob@example.com",
    );
  });

  it("lists each change as a diff, leaving out the baseline, and undoes the newest", () => {
    const onRestore = vi.fn();
    render(
      <MandateHistory
        revisions={REVISIONS}
        current="Help with releases and on-call."
        canRestore
        restoring={false}
        blocked={false}
        error={null}
        onRestore={onRestore}
      />,
    );
    const changes = within(screen.getByRole("list")).getAllByRole("listitem");
    expect(changes).toHaveLength(2);
    expect(screen.getAllByTestId("factory-mandate-history-diff")[0].textContent).toContain(
      "on-call",
    );
    fireEvent.click(within(changes[0]).getByRole("button", { name: "Undo" }));
    expect(onRestore).toHaveBeenCalledWith(REVISIONS[1]);
    // An older version can be put back; the current text isn't offered again.
    fireEvent.click(within(changes[1]).getByRole("button", { name: "Restore this version" }));
    expect(onRestore).toHaveBeenLastCalledWith(REVISIONS[1]);
  });

  it("shows the history without restore actions to someone who can't restore", () => {
    render(
      <MandateHistory
        revisions={REVISIONS}
        current="Help with releases and on-call."
        canRestore={false}
        restoring={false}
        blocked={false}
        error={null}
        onRestore={() => undefined}
      />,
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("holds restores while the mandate has unsaved edits", () => {
    render(
      <MandateHistory
        revisions={REVISIONS}
        current="Help with releases and on-call."
        canRestore
        restoring={false}
        blocked
        error={null}
        onRestore={() => undefined}
      />,
    );
    expect(screen.getByText(/Save or cancel your edits/)).toBeTruthy();
    for (const button of screen.getAllByRole("button"))
      expect(button).toHaveProperty("disabled", true);
  });

  it("shows nothing before the first change", () => {
    const { container } = render(
      <MandateHistory
        revisions={[revision("r1", "x", { via: "baseline" })]}
        current="x"
        canRestore
        restoring={false}
        blocked={false}
        error={null}
        onRestore={() => undefined}
      />,
    );
    expect(container.textContent).toBe("");
  });
});
