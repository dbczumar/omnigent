import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { resetOpenedTasksForTesting, useOpenedTaskIds } from "./taskOpened";
import {
  backFromTaskDetail,
  focusNextAgentThread,
  getFocusedTask,
  openTask,
  openTaskFromTask,
  showTaskDetail,
  useTaskBackTarget,
  useTaskDetailShown,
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

describe("back from a task opened from another task", () => {
  const PARENT = { projectId: "p-agent", ticketId: "t-2", number: 2, title: "Collect the changes" };
  const RELATED = { projectId: "p-agent", ticketId: "t-1", number: 1, title: "Publish the notes" };

  it("returns to each task in turn, then to the list", () => {
    openTask("chat-1", PARENT);
    showTaskDetail("chat-1");
    const back = renderHook(() => useTaskBackTarget("chat-1"));
    const shown = renderHook(() => useTaskDetailShown("chat-1"));
    expect(back.result.current).toBeNull();

    act(() => openTaskFromTask("chat-1", RELATED));
    act(() => openTaskFromTask("chat-1", TASK));
    expect(getFocusedTask("chat-1")).toEqual(TASK);
    expect(back.result.current).toEqual(RELATED);

    act(() => backFromTaskDetail("chat-1"));
    expect(getFocusedTask("chat-1")).toEqual(RELATED);
    expect(back.result.current).toEqual(PARENT);

    act(() => backFromTaskDetail("chat-1"));
    expect(getFocusedTask("chat-1")).toEqual(PARENT);
    expect(back.result.current).toBeNull();
    expect(shown.result.current).toBe(true);

    act(() => backFromTaskDetail("chat-1"));
    expect(shown.result.current).toBe(false);
    expect(getFocusedTask("chat-1")).toEqual(PARENT);
  });

  it("starts over when a task is opened from anywhere else", () => {
    openTask("chat-1", PARENT);
    showTaskDetail("chat-1");
    openTaskFromTask("chat-1", RELATED);
    const back = renderHook(() => useTaskBackTarget("chat-1"));
    expect(back.result.current).toEqual(PARENT);
    act(() => openTask("chat-1", TASK));
    expect(back.result.current).toBeNull();
  });
});
