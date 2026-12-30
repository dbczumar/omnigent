import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ElicitationCard } from "@/components/blocks/ApprovalCard";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { ConversationItem } from "./conversationItems";
import { itemsToBlocks } from "./itemsToBlocks";
import { buildBubbles } from "./renderItems";

function bashRequest(elicitationId: string, extraParams: Record<string, unknown> = {}) {
  return {
    type: "response.elicitation_request",
    elicitation_id: elicitationId,
    params: {
      mode: "form",
      message: "Claude wants to call **Bash**",
      phase: "pre_tool_use",
      policy_name: "claude_native_permission",
      content_preview: `Bash(${JSON.stringify({ command: "ls" })})`,
      requestedSchema: {},
      ...extraParams,
    },
  };
}

function verdict(
  elicitationId: string,
  action: "accept" | "decline",
  request: Record<string, unknown> = bashRequest(elicitationId),
): ConversationItem {
  return {
    id: `item_${elicitationId}`,
    type: "approval_verdict",
    response_id: `elicit_${elicitationId}`,
    status: "completed",
    created_at: 1_700_000_000,
    created_by: "someone@example.com",
    elicitation_id: elicitationId,
    action,
    request,
  } as ConversationItem;
}

function renderReloaded(items: ConversationItem[]) {
  const [bubble] = buildBubbles(itemsToBlocks(items), null);
  if (bubble?.kind !== "assistant") throw new Error("Expected an assistant bubble");
  const [item] = bubble.items;
  if (item?.kind !== "elicitation") throw new Error("Expected an elicitation card");
  render(
    <TooltipProvider>
      <ElicitationCard item={item} />
    </TooltipProvider>,
  );
  return screen.getByTestId("approval-card");
}

describe("itemsToBlocks — a reloaded chat keeps answered approval cards", () => {
  it("shows the approved line for a saved approval", () => {
    const line = renderReloaded([verdict("e_ok", "accept")]);
    expect(line).toHaveAttribute("data-verdict", "approved");
    expect(line).toHaveAttribute("data-state", "responded");
    expect(line).toHaveTextContent("Approved: Claude wants to call Bash · Claude Code");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows the declined line for a saved decline", () => {
    const line = renderReloaded([verdict("e_no", "decline")]);
    expect(line).toHaveAttribute("data-verdict", "declined");
    expect(line).toHaveTextContent("Declined: Claude wants to call Bash · Claude Code");
  });

  it("keeps the live card's id and doesn't credit the answerer as its author", () => {
    const [card] = itemsToBlocks([verdict("e_id", "accept")]);
    expect(card).toMatchObject({ type: "elicitation", elicitationId: "e_id" });
    expect(card?.ctx.createdBy).toBeUndefined();
  });

  it("leaves question and plan cards to the tool-call rebuild", () => {
    const question = bashRequest("e_q", { ask_user_question: { questions: [] } });
    const plan = bashRequest("e_p", { exit_plan_mode: { plan: "Do it" } });
    expect(itemsToBlocks([verdict("e_q", "accept", question)])).toEqual([]);
    expect(itemsToBlocks([verdict("e_p", "accept", plan)])).toEqual([]);
  });

  it("skips a verdict whose saved request can't be parsed", () => {
    expect(itemsToBlocks([verdict("e_bad", "accept", { type: "x" })])).toEqual([]);
  });
});
