// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { BlockRenderer } from "@/components/blocks/BlockRenderer";
import { SystemMessageView } from "@/components/blocks/SystemMessage";
import { visibleTranscriptBubbles } from "@/components/chat/Transcript";
import { ComposerPermissionPicker } from "@/components/composer/ComposerControls";
import { OmniChatViewContext } from "@/components/omniAgents/omniChatViewContext";
import {
  isAllowlistedOmniBubble,
  isAllowlistedOmniRenderItem,
  isAllowlistedOmniSystemKind,
  isInternalOmniControlText,
} from "@/lib/omniChatAllowlist";
import type { Bubble, RenderItem } from "@/lib/renderItems";
import { parseSystemMessage } from "@/lib/systemMessage";

vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ features: {} }),
}));

function userBubble(text: string, id = "u1"): Bubble {
  return {
    kind: "user",
    itemId: id,
    content: [{ type: "input_text", text }],
  };
}

function assistantBubble(items: RenderItem[], id = "a1"): Bubble {
  return {
    kind: "assistant",
    responseId: id,
    stableId: id,
    lifecycle: "completed",
    items,
    error: null,
  };
}

const rawToolItem: RenderItem = {
  kind: "tool",
  itemId: "tool-1",
  execution: {
    callId: "call-1",
    name: "Bash",
    arguments: { command: "ls" },
    argsSummary: "ls",
    agentName: "Omni",
    executedBy: "server",
    output: "ok",
  },
  state: "output-available",
  output: "ok",
  startedAt: null,
  duration: undefined,
};

const memoryWriteItem: RenderItem = {
  kind: "tool",
  itemId: "mem-1",
  execution: {
    callId: "call-mem-1",
    name: "memory_write",
    arguments: { path: "/user/prefs", content: "Prefer concise summaries." },
    argsSummary: "/user/prefs",
    agentName: "Omni",
    executedBy: "server",
    output: JSON.stringify({ path: "/user/prefs", written: true }),
  },
  state: "output-available",
  output: JSON.stringify({ path: "/user/prefs", written: true }),
  startedAt: null,
  duration: undefined,
};

const proseItem: RenderItem = {
  kind: "text",
  itemId: "txt-1",
  text: "Here is your concise weekly summary.",
  final: true,
};

const reasoningItem: RenderItem = {
  kind: "reasoning",
  itemId: "r-1",
  text: "Internal chain of thought",
  duration: 1.2,
};

const OMNI_STRICT = {
  isOmniAgentChat: true,
  showInternals: false,
  setShowInternals: () => {},
};

const OMNI_INTERNALS = {
  isOmniAgentChat: true,
  showInternals: true,
  setShowInternals: () => {},
};

describe("omniChatAllowlist", () => {
  it("allowlists only host_note among system message kinds", () => {
    expect(isAllowlistedOmniSystemKind("host_note")).toBe(true);
    expect(isAllowlistedOmniSystemKind("peer_message_wake")).toBe(false);
    expect(isAllowlistedOmniSystemKind("timer_fired")).toBe(false);
    expect(isAllowlistedOmniSystemKind("task_completed")).toBe(false);
    expect(isAllowlistedOmniSystemKind("subagent_wake")).toBe(false);
    expect(isAllowlistedOmniSystemKind("terminal_idle")).toBe(false);
    expect(isAllowlistedOmniSystemKind("generic")).toBe(false);
  });

  it("detects unparsed internal control, wait-helper, subagent, and recovery texts", () => {
    expect(isInternalOmniControlText("[System: Message from another session]")).toBe(true);
    expect(isInternalOmniControlText("[Timer check-1 fired]")).toBe(true);
    expect(isInternalOmniControlText("[Wait helper finished]")).toBe(true);
    expect(isInternalOmniControlText("[Host recovery prompt: resume]")).toBe(true);
    expect(isInternalOmniControlText("[Subagent routing: worker-2]")).toBe(true);
    expect(isInternalOmniControlText("Please summarize my open tasks.")).toBe(false);
  });

  it("filters unallowlisted plumbing out of visibleTranscriptBubbles when strictOmniAllowlist is true", () => {
    const bubbles: Bubble[] = [
      userBubble("Summarize the Q2 roadmap.", "u-human"),
      userBubble("[System: Message from another session]\nWake up", "u-peer"),
      userBubble("[System: timer t-1 fired]\nCheck build", "u-timer"),
      userBubble("[Wait helper finished] done", "u-wait"),
      userBubble("[Host note: cut by a restart — resume work]", "u-host"),
      assistantBubble([rawToolItem, reasoningItem], "a-tools-only"),
      assistantBubble([rawToolItem, proseItem], "a-prose"),
      { kind: "subagent_activity", itemId: "sub-1", data: { status: "running" } } as Bubble,
    ];

    const filtered = visibleTranscriptBubbles(bubbles, false, true);
    expect(
      filtered.map((b) => (b.kind === "assistant" ? b.stableId : "itemId" in b ? b.itemId : "")),
    ).toEqual(["u-human", "u-host", "a-prose"]);
  });

  it("allowlists assistant prose, elicitations, and approved diff-first cards but hides raw tools and reasoning", () => {
    expect(isAllowlistedOmniRenderItem(proseItem)).toBe(true);
    expect(isAllowlistedOmniRenderItem(memoryWriteItem)).toBe(true);
    expect(isAllowlistedOmniRenderItem(rawToolItem)).toBe(false);
    expect(isAllowlistedOmniRenderItem(reasoningItem)).toBe(false);
    expect(isAllowlistedOmniBubble(assistantBubble([memoryWriteItem]))).toBe(true);
  });

  it("hides non-host_note SystemMessageView in normal Omni chat and reveals it when Manager opens internals", () => {
    const timerMsg = parseSystemMessage("[System: timer t-1 fired]\nWake")!;
    const hostMsg = parseSystemMessage("[Host note: cut by a restart]")!;

    const { rerender } = render(
      <OmniChatViewContext.Provider value={OMNI_STRICT}>
        <SystemMessageView message={timerMsg} />
        <SystemMessageView message={hostMsg} />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.queryByText(/timer/i)).toBeNull();
    expect(screen.getByText(/Host restarted/i)).toBeTruthy();

    rerender(
      <OmniChatViewContext.Provider value={OMNI_INTERNALS}>
        <SystemMessageView message={timerMsg} />
        <SystemMessageView message={hostMsg} />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.getByText(/Timer t-1 fired/i)).toBeTruthy();
  });

  it("filters raw tools out of BlockRenderer in normal Omni chat while preserving prose, and restores them when showInternals is true", () => {
    const { rerender } = render(
      <OmniChatViewContext.Provider value={OMNI_STRICT}>
        <BlockRenderer items={[rawToolItem, proseItem]} sessionStatus="idle" />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.getByText("Here is your concise weekly summary.")).toBeTruthy();
    expect(screen.queryByText(/Listed 1 directory/i)).toBeNull();

    rerender(
      <OmniChatViewContext.Provider value={OMNI_INTERNALS}>
        <BlockRenderer items={[rawToolItem, proseItem]} sessionStatus="idle" defaultExpanded />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.getByText("Here is your concise weekly summary.")).toBeTruthy();
    expect(screen.getByText(/Listed 1 directory/i)).toBeTruthy();
  });

  it("suppresses the unhydrated Permission mode placeholder flash in normal Omni chat", () => {
    const { rerender } = render(
      <OmniChatViewContext.Provider value={OMNI_STRICT}>
        <ComposerPermissionPicker
          label="Permission mode"
          value="Permission mode"
          selectedValue={null}
          options={[{ value: "auto", label: "Auto" }]}
          onSelect={() => {}}
        />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.queryByText("Permission mode")).toBeNull();

    rerender(
      <OmniChatViewContext.Provider value={OMNI_STRICT}>
        <ComposerPermissionPicker
          label="Permission mode"
          value="Auto"
          selectedValue="auto"
          options={[{ value: "auto", label: "Auto" }]}
          onSelect={() => {}}
        />
      </OmniChatViewContext.Provider>,
    );

    expect(screen.getByText("Auto")).toBeTruthy();
  });
});
