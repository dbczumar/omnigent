// The panel's project-file tab runs the real file viewer over the network it would use, so a
// dialog-only control or a refetch loop shows here rather than behind a stub.
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { ProjectFileTabViewer } from "./ProjectFileViewer";
import { comment, mount, serve } from "./projectFileViewerTestUtils";

const tab = () => (
  <ProjectFileTabViewer projectId="project" fileId="file" onClose={() => undefined} />
);

it("renders a markdown project file in the panel's real viewer", async () => {
  await serve();

  mount(tab());

  expect(await screen.findByText("Release checklist before publishing")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Design notes" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Full screen" })).toBeNull();
  expect(screen.queryByText(/Unable to display/)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("re-reads a refused file a bounded number of times", async () => {
  const state = await serve();
  state.contentStatus = 403;
  const metadataReads = () =>
    state.requests.filter(
      (row) => row.method === "GET" && row.url.pathname === "/v1/projects/project/files/file",
    ).length;

  mount(tab());
  await waitFor(() => expect(metadataReads()).toBeGreaterThan(0));
  await act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 300);
      }),
  );

  expect(metadataReads()).toBeLessThanOrEqual(3);
});

it.each([
  ["an editor", 2],
  ["a manager", 3],
])("lets %s comment on the file from the panel", async (_, permissionLevel) => {
  const state = await serve();
  state.permissionLevel = permissionLevel;

  mount(tab());

  await screen.findByText("Release checklist before publishing");
  await waitFor(() => expect(screen.getByLabelText("File comment")).toBeVisible());
  expect(screen.queryByText("You have read-only access to this project's files.")).toBeNull();
  fireEvent.change(screen.getByLabelText("File comment"), {
    target: { value: "Panel comment" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Post comment" }));

  await waitFor(() => expect(state.posted).toHaveLength(1));
  expect(state.posted[0]).toMatchObject({ body: "Panel comment" });
});

it("shows a viewer the read-only note and no comment composer", async () => {
  const state = await serve();
  state.comments = [{ ...comment }];

  mount(tab());

  expect(
    await screen.findByText("You have read-only access to this project's files."),
  ).toBeVisible();
  expect(screen.queryByLabelText("File comment")).toBeNull();
  expect(state.posted).toEqual([]);
});

it("reads a viewer's file at read-only when the project's level cannot be read", async () => {
  const state = await serve();
  state.permissionLevel = 3;
  state.settingsStatus = 403;

  mount(tab());

  await screen.findByText("Release checklist before publishing");
  await act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 100);
      }),
  );
  expect(screen.queryByLabelText("File comment")).toBeNull();
  expect(screen.getByText("You have read-only access to this project's files.")).toBeVisible();
});
