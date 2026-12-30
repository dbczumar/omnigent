import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { resetOpenedTasksForTesting, useOpenedTaskIds } from "./taskOpened";
import {
  focusNextAgentThread,
  openTask,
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

describe("opening a task in a chat marks it opened", () => {
  it("clears the tray's dot for the task a chat is focused on", () => {
    resetOpenedTasksForTesting();
    const { result } = renderHook(() => useOpenedTaskIds());
    expect(result.current.has(TASK.ticketId)).toBe(false);
    // The same call the chat's task links, the Tasks panel and the tray all reach.
    act(() => openTask("chat-1", TASK));
    expect(result.current.has(TASK.ticketId)).toBe(true);
  });
});
