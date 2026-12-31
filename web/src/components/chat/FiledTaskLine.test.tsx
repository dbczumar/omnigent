import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { useChatStore } from "@/store/chatStore";
import { FiledTaskLine } from "./FiledTaskLine";

const LONG_TITLE =
  "Reply to the vendor about the renewal terms and the revised pricing schedule for next year";

function renderLine() {
  return render(
    <MemoryRouter>
      <FiledTaskLine
        ticketId="ticket-1"
        projectId="project-1"
        title={LONG_TITLE}
        source="Gmail"
        filedAt={1_700_000_000}
      />
    </MemoryRouter>,
  );
}

describe("FiledTaskLine", () => {
  const previousConversation = useChatStore.getState().conversationId;
  afterEach(() => useChatStore.setState({ conversationId: previousConversation }));

  it.each([
    ["in a chat", "conv-1"],
    ["outside a chat", null],
  ])("wraps the title to two lines instead of cutting it %s", (_, conversationId) => {
    useChatStore.setState({ conversationId });
    renderLine();
    const title = screen.getByTestId("filed-task-line-title");
    expect(title).toHaveTextContent(LONG_TITLE);
    expect(title).toHaveClass("line-clamp-2", "break-words");
    expect(title).not.toHaveClass("truncate");
    const line = screen.getByTestId("filed-task-line");
    for (const node of line.querySelectorAll("*")) {
      expect(node).not.toHaveClass("whitespace-nowrap");
    }
  });

  it("puts the source and time after the title, free to drop to their own line", () => {
    useChatStore.setState({ conversationId: "conv-1" });
    renderLine();
    const title = screen.getByTestId("filed-task-line-title");
    const source = screen.getByTestId("filed-task-line-source");
    expect(title.compareDocumentPosition(source) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The source no longer claims a share of the row ahead of the title.
    expect(source).not.toHaveClass("shrink-0");
    expect(source.className).not.toMatch(/max-w-\[/);
    expect(source.parentElement!.parentElement).toHaveClass("flex-wrap");
    expect(screen.getByTestId("filed-task-line")).toHaveTextContent(
      `Filed ${LONG_TITLE} from Gmail`,
    );
  });
});
