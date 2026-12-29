import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it } from "vitest";

import { TaskSortMenu, useTaskSort } from "./TaskSortMenu";

function SortedLabel() {
  const [sort, setSort] = useTaskSort();
  return (
    <>
      <TaskSortMenu sort={sort} onSortChange={setSort} />
      <output data-testid="sort">{sort}</output>
    </>
  );
}

beforeEach(() => window.localStorage.clear());
afterEach(cleanup);

it("offers each order, checks the current one and keeps the choice across a reload", async () => {
  const user = userEvent.setup();
  const first = render(<SortedLabel />);
  expect(screen.getByTestId("sort")).toHaveTextContent("default");

  await user.click(screen.getByRole("button", { name: "Sort" }));
  const items = await screen.findAllByRole("menuitemradio");
  expect(items.map((item) => item.textContent)).toEqual([
    "DefaultWhat waits on you, then priority, then latest change",
    "Priority",
    "Last updated",
    "Date created",
    "Target date",
  ]);
  expect(screen.getByRole("menuitemradio", { name: /^Default/ })).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await user.click(screen.getByRole("menuitemradio", { name: "Target date" }));
  expect(screen.getByTestId("sort")).toHaveTextContent("target");

  // A reload reads the choice back.
  first.unmount();
  render(<SortedLabel />);
  expect(screen.getByTestId("sort")).toHaveTextContent("target");
  await user.click(screen.getByRole("button", { name: "Sort" }));
  expect(await screen.findByRole("menuitemradio", { name: "Target date" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
});

it("falls back to the default for a stored value it doesn't know", () => {
  window.localStorage.setItem("omnigent:tasks-sort", "oldest");
  render(<SortedLabel />);
  expect(screen.getByTestId("sort")).toHaveTextContent("default");
});
