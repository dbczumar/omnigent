import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RoleRevision } from "@/lib/factoryApi";
import { RoleHistory, roleChangeSummary } from "./RoleHistory";

const NOW = Math.floor(Date.now() / 1000);

function revision(id: string, text: string, rest: Partial<RoleRevision> = {}): RoleRevision {
  return {
    id,
    text,
    at: NOW - 60,
    via: "session",
    user_id: null,
    session_id: "s1",
    role: "Lead",
    restored_from: null,
    identity_id: "a".repeat(32),
    name: "Release captain",
    present: true,
    ...rest,
  };
}

// Newest first: the agent added the role, then changed its instructions.
const REVISIONS = [
  revision("r3", "Cut releases and run the checklist."),
  revision("r2", "Cut releases."),
  revision("r1", "", { via: "baseline", name: null, present: false }),
];

afterEach(cleanup);

describe("role change history", () => {
  it("says what each change did", () => {
    expect(roleChangeSummary(REVISIONS[1], REVISIONS[2])).toBe("Added the role");
    expect(roleChangeSummary(REVISIONS[0], REVISIONS[1])).toBe("Changed the instructions");
    expect(roleChangeSummary(revision("x", "", { name: "Captain" }), REVISIONS[1])).toBe(
      "Renamed from Release captain to Captain",
    );
    expect(roleChangeSummary(revision("x", "", { present: false }), REVISIONS[0])).toBe(
      "Retired the role",
    );
  });

  it("lists the agent's changes and undoes the newest", () => {
    const onRestore = vi.fn();
    render(
      <RoleHistory
        revisions={REVISIONS}
        canRestore
        restoring={false}
        blocked={false}
        error={null}
        onRestore={onRestore}
      />,
    );
    const changes = within(screen.getByRole("list")).getAllByRole("listitem");
    expect(changes).toHaveLength(2);
    expect(within(changes[0]).getByText(/The agent \(Lead\)/)).toBeTruthy();
    expect(screen.getAllByTestId("factory-role-history-diff")[0].textContent).toContain(
      "checklist",
    );
    fireEvent.click(within(changes[0]).getByRole("button", { name: "Undo" }));
    expect(onRestore).toHaveBeenCalledWith(REVISIONS[1]);
    fireEvent.click(within(changes[1]).getByRole("button", { name: "Restore this version" }));
    expect(onRestore).toHaveBeenLastCalledWith(REVISIONS[1]);
  });

  it("offers no restore to someone who can't restore, and holds it during edits", () => {
    const { rerender } = render(
      <RoleHistory
        revisions={REVISIONS}
        canRestore={false}
        restoring={false}
        blocked={false}
        error={null}
        onRestore={() => undefined}
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();
    rerender(
      <RoleHistory
        revisions={REVISIONS}
        canRestore
        restoring={false}
        blocked
        error={null}
        onRestore={() => undefined}
      />,
    );
    expect(screen.getByText(/Save or discard your edits/)).toBeTruthy();
    for (const button of screen.getAllByRole("button"))
      expect(button).toHaveProperty("disabled", true);
  });

  it("shows nothing for a role with no changes", () => {
    const { container } = render(
      <RoleHistory
        revisions={[]}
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
