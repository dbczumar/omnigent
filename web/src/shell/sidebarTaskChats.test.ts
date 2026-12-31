import { describe, expect, it } from "vitest";
import { OMNI_AGENT_TASK_CHAT_LABEL, OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { withoutTaskChats } from "./sidebarTaskChats";

describe("withoutTaskChats", () => {
  it("drops a task's own chats and keeps every other row", () => {
    const thread = { id: "thread", labels: { [OMNI_AGENT_THREAD_LABEL]: "agent_1" } };
    const plain = { id: "plain", labels: {} };
    const taskChat = { id: "task", labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "ticket_1" } };
    // Two chats from a double first open: neither lists, whichever claim won.
    const loser = { id: "loser", labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "ticket_1" } };
    expect(withoutTaskChats([thread, taskChat, plain, loser]).map((row) => row.id)).toEqual([
      "thread",
      "plain",
    ]);
  });

  it("keeps an emptied label's chat, and returns the same list when nothing drops", () => {
    const rows = [{ id: "cleared", labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "" } }, { id: "x" }];
    expect(withoutTaskChats(rows)).toBe(rows);
  });
});
