import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { PageHeader, PageHeaderNewButton } from "@/components/PageHeader";
import { expectSharedPageHeader } from "@/test/pageHeader";

afterEach(cleanup);

describe("PageHeader", () => {
  it("renders the title row, the subtitle under it and the New button with its plus", () => {
    render(
      <PageHeader
        title="Things"
        titleAccessory={<span data-testid="accessory" />}
        subtitle="Everything in one place."
        action={<PageHeaderNewButton>New thing</PageHeaderNewButton>}
      />,
    );
    expectSharedPageHeader({
      title: "Things",
      subtitle: "Everything in one place.",
      newButton: "New thing",
    });
    // The subtitle is a sibling of the title row, not inside it, so a phone can't squeeze it.
    const row = screen.getByTestId("page-header").firstElementChild;
    expect(row?.contains(screen.getByRole("heading", { name: "Things" }))).toBe(true);
    expect(row?.contains(screen.getByText("Everything in one place."))).toBe(false);
    expect(screen.getByTestId("accessory")).toBeInTheDocument();
  });

  it("omits the subtitle when there is none", () => {
    render(<PageHeader title="Things" />);
    expect(screen.getByTestId("page-header").querySelector("p")).toBeNull();
  });
});
