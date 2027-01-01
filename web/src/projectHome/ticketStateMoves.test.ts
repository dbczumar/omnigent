import { describe, expect, it } from "vitest";

import type { FactoryStage } from "@/lib/factoryApi";
import { ticketStateMoves } from "@/projectHome/ticketStateMoves";

const STAGES: FactoryStage[] = [
  { id: "todo", name: "To do", is_complete: false, outcome: null },
  { id: "doing", name: "Doing", is_complete: false, outcome: null },
  { id: "done", name: "Done", is_complete: true, outcome: "done" },
  { id: "dropped", name: "Canceled", is_complete: true, outcome: "cancelled" },
];

const REQUESTER = "requester@example.com";
const OTHER = "other@example.com";

describe("ticketStateMoves", () => {
  it("offers a requester on an open task done then cancel", () => {
    expect(
      ticketStateMoves({ stageId: "doing", requestedBy: REQUESTER }, STAGES, REQUESTER, true),
    ).toEqual([
      { kind: "done", stageId: "done" },
      { kind: "cancel", stageId: "dropped" },
    ]);
  });

  it("offers a non-requester who can edit the board done, but no cancel", () => {
    expect(
      ticketStateMoves({ stageId: "todo", requestedBy: REQUESTER }, STAGES, OTHER, true),
    ).toEqual([{ kind: "done", stageId: "done" }]);
  });

  it("offers no cancel when the viewer is unknown", () => {
    expect(
      ticketStateMoves({ stageId: "todo", requestedBy: REQUESTER }, STAGES, null, true),
    ).toEqual([{ kind: "done", stageId: "done" }]);
  });

  it("offers nothing to a viewer who cannot edit the board", () => {
    expect(
      ticketStateMoves({ stageId: "doing", requestedBy: REQUESTER }, STAGES, REQUESTER, false),
    ).toEqual([]);
  });

  it.each(["done", "dropped"])(
    "offers only reopen to the first active stage on finished task %s",
    (stageId) => {
      expect(
        ticketStateMoves({ stageId, requestedBy: REQUESTER }, STAGES, REQUESTER, true),
      ).toEqual([{ kind: "reopen", stageId: "todo" }]);
    },
  );

  it("offers no cancel when the board has no canceled end stage", () => {
    const withoutCancel = STAGES.filter((stage) => stage.id !== "dropped");
    expect(
      ticketStateMoves(
        { stageId: "doing", requestedBy: REQUESTER },
        withoutCancel,
        REQUESTER,
        true,
      ),
    ).toEqual([{ kind: "done", stageId: "done" }]);
  });
});
