// A finished Omni Agent turn folds its work behind one "Worked" row, even when an
// approval card or an automation chip sits in the middle of it.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ELICITATION_RESPONSE_PREFIX,
  type AnyBlock,
  type BlockContext,
  type ElicitationBlock,
} from "@/lib/blocks";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { useChatStore } from "@/store/chatStore";
import { Transcript } from "./Transcript";

const CHAT = "conv_agent";
const STARTED_AT_S = 1_700_000_000;
const TASK = {
  id: "task_1",
  name: "Morning check",
  rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
  timezone: "UTC",
};

/** A block's context: its item, the response it belongs to, and seconds into the turn. */
const ctx = (itemId: string | null, responseId: string, atS: number): BlockContext => ({
  agent: null,
  depth: 0,
  turn: 1,
  timestamp: 0,
  responseId,
  itemId,
  createdAtS: STARTED_AT_S + atS,
});
const said = (atS: number): AnyBlock => ({
  type: "user_message",
  ctx: ctx("u1", "", atS),
  content: [{ type: "input_text", text: "Check in every morning" }],
});
const replied = (itemId: string, text: string, responseId: string, atS: number): AnyBlock => ({
  type: "text_done",
  ctx: ctx(itemId, responseId, atS),
  fullText: text,
  hasCodeBlocks: false,
});
const ran = (callId: string, name: string, output: string, responseId: string, atS: number) => {
  const block: AnyBlock[] = [
    {
      type: "tool_group",
      ctx: ctx(`fc_${callId}`, responseId, atS),
      executions: [
        {
          name,
          arguments: {},
          argsSummary: "",
          callId,
          agentName: "assistant",
          executedBy: "server",
          output: null,
        },
      ],
      iteration: 0,
    },
    {
      type: "tool_result",
      ctx: ctx(`fco_${callId}`, responseId, atS),
      name,
      callId,
      agentName: "assistant",
      output,
    },
  ];
  return block;
};
const approval = (id: string, atS: number, status: ElicitationBlock["status"]): AnyBlock => ({
  type: "elicitation",
  ctx: ctx(null, `${ELICITATION_RESPONSE_PREFIX}${id}`, atS),
  elicitationId: id,
  message: "Create the automation?",
  phase: "tool_call",
  policyName: "ask_on_change",
  contentPreview: "",
  requestedSchema: {},
  status,
  response: status === "responded" ? { action: "accept" } : null,
});

/** The turn as it streams in: work, a card to approve, then the approved work and the reply. */
const turn = (status: ElicitationBlock["status"] = "responded"): AnyBlock[] => [
  said(0),
  replied("m1", "Looking at your schedule.", "r1", 2),
  ...ran("c1", "Bash", "ok", "r1", 3),
  approval("card", 4, status),
  ...(status === "pending"
    ? []
    : [
        ...ran("c2", "sys_scheduled_task_create", JSON.stringify(TASK), "r1", 10),
        ...ran("c3", "Bash", "ok", "r1", 11),
        replied("m2", "Done. It runs every morning.", "r1", 12),
      ]),
];

function showChat(blocks: AnyBlock[], { agentThread = true } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["session", CHAT], {
    labels: agentThread ? { [OMNI_AGENT_THREAD_LABEL]: "agent_1" } : {},
  });
  useChatStore.setState({
    conversationId: CHAT,
    blocks,
    sessionStatus: "idle",
    loadingConversation: false,
  });
  render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
        <MemoryRouter>
          <Transcript
            setConversationEl={() => {}}
            containerEl={null}
            scroller={null}
            setScroller={() => {}}
            sendScrollNonce={0}
            hasMoreHistory={false}
            loadingMoreHistory={false}
            isMobileViewport={false}
            showsWorking={false}
            agentsError={null}
            sandboxLaunching={false}
            spacerMeasureRef={{ current: null }}
          />
        </MemoryRouter>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

const assistantBubbles = () =>
  screen
    .getAllByTestId("message-bubble")
    .filter((bubble) => bubble.getAttribute("data-role") === "assistant");

describe("a finished turn with an approved card", () => {
  const initial = useChatStore.getState();
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ data: [], has_more: false })),
    );
  });
  afterEach(() => {
    cleanup();
    useChatStore.setState(initial, true);
    vi.unstubAllGlobals();
  });

  it("shows one Worked row for the whole turn in an Omni Agent chat", () => {
    showChat(turn());
    const folds = screen.getAllByTestId("turn-worked-fold");
    expect(folds).toHaveLength(1);
    // One bubble leaves no empty action rows between the request and the reply.
    expect(assistantBubbles()).toHaveLength(1);
    expect(screen.getByText("Done. It runs every morning.")).toBeVisible();
    const chip = screen.getByTestId("automation-chip");
    expect(chip).toHaveTextContent("Morning check");
    expect(folds[0]!.contains(chip)).toBe(false);
    expect(screen.queryByText("Create the automation?")).toBeNull();

    fireEvent.click(within(folds[0]!).getByRole("button", { name: "Worked for 10s" }));
    expect(within(folds[0]!).getByText("Looking at your schedule.")).toBeVisible();
    expect(within(folds[0]!).getByText("Create the automation?")).toBeVisible();
  });

  it("settles to one Worked row when the card is approved while the chat is open", async () => {
    showChat(turn("pending"));
    expect(screen.getByText("Create the automation?")).toBeVisible();
    act(() => useChatStore.setState({ blocks: turn() }));
    expect(await screen.findByText("Done. It runs every morning.")).toBeVisible();
    await vi.waitFor(() => expect(screen.getAllByTestId("turn-worked-fold")).toHaveLength(1));
    expect(assistantBubbles()).toHaveLength(1);
  });

  it("leaves a plain session's transcript as it is", () => {
    showChat(turn(), { agentThread: false });
    expect(assistantBubbles()).toHaveLength(3);
  });
});
