// Unit tests for `harnessSwitch.ts`: the switch request's wire shape and error
// surface, and the reader for the `session.harness.switched` transcript item.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./apiError";
import {
  HARNESS_SWITCHED_EVENT_TYPE,
  readHarnessSwitch,
  switchSessionHarness,
} from "./harnessSwitch";
import { readSubagentActivity } from "./subagentActivity";

function mockJsonResponse(
  body: unknown,
  init?: { ok?: boolean; status?: number; statusText?: string },
): Response {
  return {
    ok: init?.ok ?? true,
    status: init?.status ?? 200,
    statusText: init?.statusText ?? "OK",
    json: async () => body,
  } as unknown as Response;
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A harness-switch item as the server publishes it on the live stream. */
function switchItem(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "item_switch",
    type: "resource_event",
    response_id: "harness_switch_abc",
    event_type: HARNESS_SWITCHED_EVENT_TYPE,
    resource_id: "codex-native",
    resource_type: "harness",
    resource: {
      from_agent_id: "claude-native",
      from_agent_name: "Claude Code",
      from_label: "Claude Code",
      to_agent_id: "codex-native",
      to_agent_name: "Codex",
      to_label: "Codex",
    },
    ...overrides,
  };
}

describe("readHarnessSwitch", () => {
  it("reads the from and to labels from a switch item", () => {
    expect(readHarnessSwitch(switchItem())).toEqual({
      from: "Claude Code",
      to: "Codex",
      carried: true,
    });
  });

  it("falls back to the agent names when a label is missing", () => {
    const item = switchItem({
      resource: {
        from_agent_name: "Claude Code",
        from_label: null,
        to_agent_name: "Codex",
        to_label: "",
      },
    });
    expect(readHarnessSwitch(item)).toEqual({ from: "Claude Code", to: "Codex", carried: true });
  });

  it("returns null when either side has no name", () => {
    const item = switchItem({ resource: { from_label: "Claude Code" } });
    expect(readHarnessSwitch(item)).toBeNull();
  });

  it("ignores other resource events and non-resource items", () => {
    expect(readHarnessSwitch(switchItem({ event_type: "session.subagent.delegated" }))).toBeNull();
    expect(readHarnessSwitch(switchItem({ type: "message" }))).toBeNull();
    expect(readHarnessSwitch(switchItem({ resource: undefined }))).toBeNull();
  });

  it("is not read as a sub-agent marker", () => {
    expect(readSubagentActivity(switchItem())).toBeNull();
  });
});

describe("switchSessionHarness", () => {
  it("posts the agent id to the switch-harness route and returns camelCase", async () => {
    fetchMock.mockResolvedValueOnce(
      mockJsonResponse({
        session_id: "conv_abc",
        agent_id: "codex-native",
        agent_name: "Codex",
        previous_agent_name: "Claude Code",
        harness_label: "Codex",
        previous_harness_label: "Claude Code",
        item_id: "item_switch",
      }),
    );

    const result = await switchSessionHarness("conv_abc", "codex-native");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/v1/sessions/conv_abc/switch-harness");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ agent_id: "codex-native" });
    expect(result).toEqual({
      sessionId: "conv_abc",
      agentId: "codex-native",
      agentName: "Codex",
      previousAgentName: "Claude Code",
      harnessLabel: "Codex",
      previousHarnessLabel: "Claude Code",
      itemId: "item_switch",
    });
  });

  it("rejects with the server's status so callers can tell a 409 from a 403", async () => {
    fetchMock.mockResolvedValueOnce(
      mockJsonResponse(
        { detail: "The running turn did not end in time." },
        { ok: false, status: 409, statusText: "Conflict" },
      ),
    );

    const error = await switchSessionHarness("conv_abc", "codex-native").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
  });
});

describe("readHarnessSwitch carry flag", () => {
  it("reports a switch whose new harness started without the thread", () => {
    const item = switchItem();
    (item.resource as Record<string, unknown>).carry_history = false;
    expect(readHarnessSwitch(item)).toEqual({ from: "Claude Code", to: "Codex", carried: false });
  });
});
