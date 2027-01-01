import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { markTaskOpened, resetOpenedTasksForTesting, useOpenedTaskIds } from "./taskOpened";

beforeEach(() => {
  resetOpenedTasksForTesting();
});

describe("useOpenedTaskIds", () => {
  it("forgets every opened task when another tab clears the storage", () => {
    markTaskOpened("t-1");
    const { result } = renderHook(() => useOpenedTaskIds());
    expect(result.current.has("t-1")).toBe(true);
    // A cleared storage reports a null key, not the tasks' own key.
    act(() => {
      window.localStorage.clear();
      window.dispatchEvent(new StorageEvent("storage", { key: null }));
    });
    expect(result.current.has("t-1")).toBe(false);
  });
});
