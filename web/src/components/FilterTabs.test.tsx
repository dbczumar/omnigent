import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FilterTabs } from "./FilterTabs";

afterEach(cleanup);

const OPTIONS = [
  { value: "a", label: "Alpha" },
  { value: "b", label: "Beta" },
] as const;

describe("FilterTabs", () => {
  it("marks the selected tab pressed and gray, and reports clicks", () => {
    const onChange = vi.fn();
    render(
      <FilterTabs
        options={OPTIONS}
        value="a"
        onChange={onChange}
        ariaLabel="Pick one"
        testIdPrefix="pick"
      />,
    );
    expect(screen.getByRole("group", { name: "Pick one" })).toBeInTheDocument();
    const alpha = screen.getByTestId("pick-a");
    expect(alpha).toHaveAttribute("aria-pressed", "true");
    expect(alpha).toHaveClass("bg-muted", "text-foreground");
    expect(screen.getByTestId("pick-b")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("pick-b")).toHaveClass("text-muted-foreground");

    fireEvent.click(screen.getByRole("button", { name: "Beta" }));
    expect(onChange).toHaveBeenCalledWith("b");
  });
});
