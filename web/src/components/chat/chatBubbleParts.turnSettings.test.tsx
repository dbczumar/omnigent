import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bubble, RenderItem } from "@/lib/renderItems";
import { useChatStore } from "@/store/chatStore";
import { BubbleView } from "./chatBubbleParts";
import { splitTurnSettings } from "./turnSettings";

const LONG_MODEL = "example-provider-claude-haiku-4-5-20251001-with-a-long-deployment-suffix";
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

  it("keeps the info on a reply that has only an error and no action row", async () => {
    const user = userEvent.setup();
    const error: RenderItem = {
      kind: "error",
      itemId: "err",
      message: "The model is unavailable",
      source: "execution",
      code: "server_error",
    };
    renderReply({ ...reply([command("model", LONG_MODEL), error]), lifecycle: "failed" });

    expect(screen.queryByTestId("slash-command-card")).toBeNull();
    expect(screen.queryByTestId("reply-actions-menu")).toBeNull();
    expect(screen.getByTestId("message-info-row")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Message info" }));
    expect((await screen.findByTestId("message-info-model")).textContent).toBe(LONG_MODEL);
  });

  it("keeps a model command that didn't apply visible in the body", () => {
    renderReply(reply([command("model", "bogus", "Model 'bogus' not found"), answer]));

    expect(screen.getByTestId("slash-command-card").textContent).toContain("Command model bogus");
    expect(screen.queryByRole("button", { name: "Message info" })).toBeNull();
  });
});

describe("splitTurnSettings", () => {
  it("returns the same items when the turn changed no settings", () => {
    const items = [answer, command("clear", "")];
    const split = splitTurnSettings(items);
    expect(split.items).toBe(items);
    expect(split.settings).toBeNull();
  });

  it("prefers the acknowledgement over the typed argument", () => {
    const split = splitTurnSettings([
      command("model", "opus", "Set model to Opus 5.5 and saved as your default for new sessions"),
      answer,
    ]);
    expect(split.items).toEqual([answer]);
    expect(split.settings).toEqual({ model: "Opus 5.5" });
  });

  it("reads the acknowledgement without arguments and keeps the last applied value", () => {
    const split = splitTurnSettings([
      command("model", "sonnet"),
      command("model", "", "Set model to Opus 5.5"),
      command("effort", "", "Set effort level to max"),
      answer,
    ]);
    expect(split.items).toEqual([answer]);
    expect(split.settings).toEqual({ model: "Opus 5.5", effort: "max" });
  });

  it("keeps receipts that set nothing it can name, without overriding an earlier value", () => {
    const failed = command("model", "bogus", "Model 'bogus' not found");
    const pending = command("effort", "");
    const split = splitTurnSettings([command("model", "sonnet"), failed, pending, answer]);
    expect(split.items).toEqual([failed, pending, answer]);
    expect(split.settings).toEqual({ model: "sonnet" });
  });

  it("reads a command under a native agent's namespace", () => {
    const split = splitTurnSettings([command("claude-native-ui:model", LONG_MODEL)]);
    expect(split.items).toEqual([]);
    expect(split.settings).toEqual({ model: LONG_MODEL });
  });

  it("leaves skills named like a setting command alone", () => {
    const skill: RenderItem = {
      kind: "slash_command",
      itemId: "skill_model",
      slashKind: "skill",
      name: "model",
      arguments: "x",
      output: null,
    };
    const items = [skill];
    expect(splitTurnSettings(items).items).toBe(items);
  });
});
