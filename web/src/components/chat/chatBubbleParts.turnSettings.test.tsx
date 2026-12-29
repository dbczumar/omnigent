import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bubble, RenderItem } from "@/lib/renderItems";
import { useChatStore } from "@/store/chatStore";
import { BubbleView } from "./chatBubbleParts";
import { splitTurnSettings } from "./turnSettings";

const LONG_MODEL = "databricks-claude-haiku-4-5-20251001-with-a-very-long-deployment-suffix";
const initialStoreState = useChatStore.getState();

function command(name: string, args: string, output: string | null = null): RenderItem {
  return {
    kind: "slash_command",
    itemId: `cmd_${name}`,
    slashKind: "command",
    name,
    arguments: args,
    output,
  };
}

function reply(items: RenderItem[]): Extract<Bubble, { kind: "assistant" }> {
  return {
    kind: "assistant",
    responseId: "resp_1",
    stableId: "resp_1",
    lifecycle: "completed",
    error: null,
    items,
    createdAtS: 1_700_000_000,
  };
}

const answer: RenderItem = {
  kind: "text",
  itemId: "answer",
  text: "Here is the answer.",
  final: true,
};

function renderReply(bubble: Bubble) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <BubbleView bubble={bubble} isLastAssistant actionsPersistent />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
  useChatStore.setState({ conversationId: "conv_settings", sessionStatus: "idle", status: "idle" });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  useChatStore.setState(initialStoreState);
});

describe("reply model and effort", () => {
  it("drops the Command model and effort rows from the reply body", () => {
    renderReply(reply([command("model", LONG_MODEL), command("effort", "high"), answer]));

    expect(screen.getByText("Here is the answer.")).toBeInTheDocument();
    expect(screen.queryByTestId("slash-command-card")).toBeNull();
    expect(screen.queryByText(/Command/)).toBeNull();
  });

  it("shows the full model id and effort in the message info", async () => {
    const user = userEvent.setup();
    renderReply(reply([command("model", LONG_MODEL), command("effort", "high"), answer]));

    await user.click(screen.getByRole("button", { name: "Message info" }));

    const info = await screen.findByTestId("message-info-content");
    const model = within(info).getByTestId("message-info-model");
    expect(model.textContent).toBe(LONG_MODEL);
    // Wraps rather than truncating with an ellipsis.
    expect(model.className).toContain("[overflow-wrap:anywhere]");
    expect(model.className).not.toContain("truncate");
    expect(within(info).getByTestId("message-info-effort").textContent).toBe("high");
  });

  it("keeps other command receipts and offers no info without a setting change", () => {
    renderReply(reply([command("compact", ""), answer]));

    expect(screen.getByTestId("slash-command-card").textContent).toContain("Command compact");
    expect(screen.queryByRole("button", { name: "Message info" })).toBeNull();
  });

  it("still offers the info when the turn only switched models", async () => {
    const user = userEvent.setup();
    renderReply(reply([command("model", LONG_MODEL)]));

    expect(screen.queryByTestId("slash-command-card")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Message info" }));
    expect((await screen.findByTestId("message-info-model")).textContent).toBe(LONG_MODEL);
  });
});

describe("splitTurnSettings", () => {
  it("returns the same items when the turn changed no settings", () => {
    const items = [answer, command("clear", "")];
    const split = splitTurnSettings(items);
    expect(split.items).toBe(items);
    expect(split.settings).toBeNull();
  });

  it("reads the acknowledgement when the command had no arguments and keeps the last value", () => {
    const split = splitTurnSettings([
      command("model", "sonnet"),
      command("model", "", "Set model to Opus 5.5 and saved as your default for new sessions"),
      command("effort", "", "Set effort level to max"),
      answer,
    ]);
    expect(split.items).toEqual([answer]);
    expect(split.settings).toEqual({ model: "Opus 5.5", effort: "max" });
  });

  it("leaves skills named like a setting command alone", () => {
    const skill: RenderItem = { ...command("model", "x"), slashKind: "skill" } as RenderItem;
    expect(splitTurnSettings([skill]).items).toEqual([skill]);
  });
});
