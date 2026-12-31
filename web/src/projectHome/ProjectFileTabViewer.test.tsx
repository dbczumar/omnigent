// The panel's project-file tab runs the real file viewer over the network it would use, so a
// dialog-only control or a refetch loop shows here rather than behind a stub.
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { factoryKeys } from "@/lib/factoryApi";
import { ProjectFileTabViewer } from "./ProjectFileViewer";
import { comment, manage, mount, serve } from "./projectFileViewerTestUtils";

const tab = () => (
  <ProjectFileTabViewer projectId="project" fileId="file" onClose={() => undefined} />
);

it("renders a markdown project file in the panel's real viewer", async () => {
  await serve();

  mount(tab());

  // The first test in the file pays for loading the real viewer, which can take over a second.
  expect(
    await screen.findByText("Release checklist before publishing", {}, { timeout: 8_000 }),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Design notes" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Full screen" })).toBeNull();
  expect(screen.queryByText(/Unable to display/)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
}, 15_000);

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

it("asks through the host's leave guard before an editor's unsaved edit leaves the tab", async () => {
  const state = await serve();
  state.permissionLevel = 2;
  state.content = "# Original notes";
  let guard: (() => Promise<"leave" | "cancel">) | undefined;
  const registerLeaveGuard = vi.fn((next: () => Promise<"leave" | "cancel">) => {
    guard = next;
    return () => {
      if (guard === next) guard = undefined;
    };
  });

  mount(
    <ProjectFileTabViewer
      projectId="project"
      fileId="file"
      onClose={() => undefined}
      registerLeaveGuard={registerLeaveGuard}
    />,
  );

  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  fireEvent.change(await screen.findByLabelText("Document text"), {
    target: { value: "# Revised notes" },
  });
  await waitFor(() => expect(guard).toBeDefined());

  const answer = guard!();
  expect(await screen.findByText("Unsaved changes")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  await expect(answer).resolves.toBe("cancel");
  expect(state.requests.filter((row) => row.method === "PUT")).toEqual([]);
});

it("drops write access once a refused settings read replaces the last level", async () => {
  const state = await serve();
  state.permissionLevel = 3;
  const client = mount(tab());

  await waitFor(() => expect(client.getQueryData(factoryKeys.settings("project"))).toBeDefined());
  await screen.findByText("Release checklist before publishing");
  await waitFor(() => expect(screen.getByLabelText("File comment")).toBeVisible());

  state.settingsStatus = 403;
  await client.refetchQueries({ queryKey: factoryKeys.settings("project"), exact: true });

  await waitFor(() =>
    expect(screen.getByText("You have read-only access to this project's files.")).toBeVisible(),
  );
  expect(screen.queryByLabelText("File comment")).toBeNull();
});

it("puts a phone's file and its comment controls in the sheet's 44px touch scope", async () => {
  const state = await serve();
  state.permissionLevel = 2;

  mount(
    <ProjectFileTabViewer
      projectId="project"
      fileId="file"
      onClose={() => undefined}
      mobileOverlay
    />,
  );

  await waitFor(() => expect(screen.getByLabelText("File comment")).toBeVisible());
  const sheet = screen.getByTestId("file-viewer");
  expect(sheet).toHaveClass("fixed", "inset-0", "z-50", "project-file-sheet");
  expect(screen.getByRole("button", { name: "Post comment" }).closest(".project-file-sheet")).toBe(
    sheet,
  );
  expect(
    screen.getByRole("button", { name: /^Open(\s\d+)?$/ }).closest(".project-file-sheet"),
  ).toBe(sheet);
});

it("leaves the desktop panel's viewer out of the phone sheet", async () => {
  await serve();

  mount(tab());

  await screen.findByText("Release checklist before publishing");
  const viewer = screen.getByTestId("file-viewer");
  expect(viewer).not.toHaveClass("fixed", "project-file-sheet");
});

it("keeps the manage panel inside a phone's sheet, where the sheet covers the page", async () => {
  const state = await serve();
  state.permissionLevel = 3;

  mount(
    <ProjectFileTabViewer
      projectId="project"
      fileId="file"
      onClose={() => undefined}
      mobileOverlay
    />,
  );

  await screen.findByText("Release checklist before publishing");
  const input = await manage();
  expect(input.closest(".project-file-sheet")).toBe(screen.getByTestId("file-viewer"));
  expect(screen.queryByRole("button", { name: /^Close$/ })).toBeNull();
});

it("shows a phone's loading state in the sheet, with a way back", () => {
  const onClose = vi.fn();
  mount(<ProjectFileTabViewer projectId="project" fileId="file" onClose={onClose} mobileOverlay />);

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Loading file…");
  expect(status.closest(".project-file-sheet")).toHaveClass("fixed", "inset-0", "z-50");
  fireEvent.click(screen.getByRole("button", { name: "Close file viewer" }));
  expect(onClose).toHaveBeenCalledOnce();
});

it("shows a phone's failed read in the sheet, with a way back and a retry", async () => {
  const state = await serve();
  state.metadataStatus = 500;
  const onClose = vi.fn();
  mount(<ProjectFileTabViewer projectId="project" fileId="file" onClose={onClose} mobileOverlay />);

  const retry = await screen.findByRole("button", { name: "Retry file" });
  expect(retry.closest(".project-file-sheet")).toHaveClass("fixed", "inset-0", "z-50");
  fireEvent.click(screen.getByRole("button", { name: "Close file viewer" }));
  expect(onClose).toHaveBeenCalledOnce();
});

const topBar = async () => (await screen.findByTestId("FILESTOOLBAR")).parentElement as HTMLElement;

it("names a file once in the top bar when it has no folder", async () => {
  const state = await serve();
  state.file = { ...state.file, title: "", folder: "" };

  mount(tab());

  const bar = await topBar();
  await waitFor(() => expect(bar).toHaveTextContent("notes.md"));
  expect(bar.textContent?.match(/notes\.md/g)).toHaveLength(1);
});

it("adds a filed file's folder beside its name, still naming it once", async () => {
  const state = await serve();
  state.file = { ...state.file, title: "", folder: "reports/2026" };

  mount(tab());

  const bar = await topBar();
  await waitFor(() => expect(bar).toHaveTextContent("reports/2026"));
  expect(bar.textContent?.match(/notes\.md/g)).toHaveLength(1);
});

it("keeps the file name beside the folder when the file has a title of its own", async () => {
  const state = await serve();
  state.file = { ...state.file, folder: "reports/2026" };

  mount(tab());

  const bar = await topBar();
  await waitFor(() => expect(bar).toHaveTextContent("Design notes"));
  expect(bar).toHaveTextContent("reports/2026/notes.md");
});
