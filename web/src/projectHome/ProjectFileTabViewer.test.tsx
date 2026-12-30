// The panel's project-file tab runs the real file viewer over the network it would use, so a
// dialog-only control or a refetch loop shows here rather than behind a stub.
import { act, screen, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { ProjectFileTabViewer } from "./ProjectFileViewer";
import { mount, serve } from "./projectFileViewerTestUtils";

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
