import { afterEach, describe, expect, it } from "vitest";
import {
  focusNextAgentThread,
  peekNextAgentThreadFocus,
  resetTaskFocusForTesting,
  takeNextAgentThreadFocus,
} from "./taskFocus";

const TASK = { projectId: "p-agent", ticketId: "t-7", number: 7, title: "Ship the export" };

afterEach(() => {
  resetTaskFocusForTesting();
});

describe("the pending agent-thread focus", () => {
  it("can be peeked at without being taken, and is taken once by the thread", () => {
    focusNextAgentThread("p-agent", TASK);
    expect(peekNextAgentThreadFocus("p-agent")).toEqual(TASK);
    expect(peekNextAgentThreadFocus("p-agent")).toEqual(TASK);
    expect(takeNextAgentThreadFocus("p-agent", Date.now())).toEqual(TASK);
    expect(peekNextAgentThreadFocus("p-agent")).toBeNull();
    expect(takeNextAgentThreadFocus("p-agent", Date.now())).toBeNull();
  });
});
