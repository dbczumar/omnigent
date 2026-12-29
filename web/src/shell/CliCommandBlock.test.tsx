import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { CliCommandBlock, renderTextWithInlineCode } from "./CliCommandBlock";

describe("renderTextWithInlineCode", () => {
  it("renders backtick spans as copyable code and leaves plain text selectable", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    render(
      <div>
        {renderTextWithInlineCode(
          "Run `omnigent login https://x` and retry, or run `omnigent setup`.",
        )}
      </div>,
    );

    // Both commands render as <code>.
    expect(screen.getByText("omnigent login https://x").tagName).toBe("CODE");
    expect(screen.getByText("omnigent setup").tagName).toBe("CODE");
    // Plain text between them is preserved.
    expect(screen.getByText(/and retry, or run/)).toBeInTheDocument();

    // Copy button copies just its command.
    fireEvent.click(screen.getAllByRole("button", { name: "Copy command" })[1]!);
    expect(writeText).toHaveBeenCalledWith("omnigent setup");

    vi.unstubAllGlobals();
  });
});

describe("CliCommandBlock", () => {
  afterEach(() => vi.unstubAllGlobals());
  const command = "omni host --server 'https://example.test/a/very/long/path?with=query'";

  it("keeps a single-line command on one unbroken line with a labelled Copy button", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    render(<CliCommandBlock command={command} testIdPrefix="connect-host" singleLine />);

    const code = screen.getByTestId("connect-host-command");
    expect(code).toHaveClass("whitespace-pre", "overflow-x-auto");
    expect(code).not.toHaveClass("break-all");
    const copy = screen.getByTestId("connect-host-copy");
    expect(copy).toHaveTextContent("Copy");
    expect(copy).toHaveAccessibleName("Copy command");

    await act(async () => {
      fireEvent.click(copy);
    });
    expect(writeText).toHaveBeenCalledWith(command);
    expect(copy).toHaveTextContent("Copied");
  });

  it("wraps by default, for multi-part commands in dialogs", () => {
    render(<CliCommandBlock command={command} testIdPrefix="resume" />);
    expect(screen.getByTestId("resume-command")).toHaveClass("break-all");
    expect(screen.getByTestId("resume-copy")).toHaveTextContent("");
  });
});
