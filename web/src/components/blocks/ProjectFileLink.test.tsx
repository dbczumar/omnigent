import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as FactoryApiModule from "@/lib/factoryApi";
import { getProjectFile } from "@/lib/factoryApi";
import { ApiError } from "@/lib/apiError";
import { FileViewerContext } from "@/shell/FileViewerContext";
import { FilePathAwareMessageResponse } from "./ChatMarkdown";
import { ProjectFileTabViewer } from "@/projectHome/ProjectFileViewer";

vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApiModule>()),
  getProjectFile: vi.fn(),
}));
vi.mock("@/shell/FileViewer", () => ({
  FileViewer: (props: { conversationId?: string; path?: string }) => (
    <span
      data-testid="file-viewer"
      data-conversation-id={props.conversationId}
      data-path={props.path}
    />
  ),
}));

const PROJECT_ID = "b".repeat(32);
const FILE_ID = "a".repeat(32);
const CONTENT_HREF = `/v1/projects/${PROJECT_ID}/files/${FILE_ID}/content`;
const TOKEN = `temp:project-file:${PROJECT_ID}:${FILE_ID}`;

function projectFile(overrides: Record<string, unknown> = {}) {
  return {
    id: FILE_ID,
    filename: "final-report.md",
    title: "Final report",
    folder: "",
    type: "file",
    content_type: "text/markdown",
    bytes: 12,
    ticket_id: null,
    ...overrides,
  };
}

function chatViewer(options: {
  openFile: () => void;
  openProjectFile?: (projectId: string, fileId: string) => void;
}) {
  return {
    openGithubTab: () => undefined,
    isChangedPath: () => false,
    conversationId: "chat-1",
    ...options,
  } as never;
}

function renderChatLink(
  href: string,
  options: { openFile: () => void; openProjectFile?: (projectId: string, fileId: string) => void },
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const viewer = chatViewer(options);
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <FileViewerContext.Provider value={viewer}>
          <FilePathAwareMessageResponse mode="static">{`[Report](${href})`}</FilePathAwareMessageResponse>
        </FileViewerContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("project file links in chat", () => {
  beforeEach(() => {
    vi.mocked(getProjectFile).mockReset();
  });

  it("opens a project file's content link in the workspace panel", () => {
    const openProjectFile = vi.fn();
    renderChatLink(CONTENT_HREF, { openFile: vi.fn(), openProjectFile });

    fireEvent.click(screen.getByRole("link", { name: "Report" }));

    expect(openProjectFile).toHaveBeenCalledWith(PROJECT_ID, FILE_ID);
  });

  it("keeps modified clicks on the browser's own download", () => {
    const openProjectFile = vi.fn();
    renderChatLink(CONTENT_HREF, { openFile: vi.fn(), openProjectFile });

    fireEvent.click(screen.getByRole("link", { name: "Report" }), { metaKey: true });

    expect(openProjectFile).not.toHaveBeenCalled();
  });

  it("leaves other links to their own behavior", () => {
    const openProjectFile = vi.fn();
    renderChatLink(`/v1/projects/${PROJECT_ID}/files/${FILE_ID}/other`, {
      openFile: vi.fn(),
      openProjectFile,
    });

    fireEvent.click(screen.getByText("Report"));

    expect(openProjectFile).not.toHaveBeenCalled();
  });

  it("keeps the chat link's streamdown mark", () => {
    renderChatLink(CONTENT_HREF, { openFile: vi.fn(), openProjectFile: vi.fn() });

    expect(screen.getByRole("link", { name: "Report" })).toHaveAttribute("data-streamdown", "link");
  });

  it("leaves a content link whose ids are not 32-hex to the browser", () => {
    const openProjectFile = vi.fn();
    renderChatLink(`/v1/projects/project/files/file/content`, {
      openFile: vi.fn(),
      openProjectFile,
    });

    expect(fireEvent.click(screen.getByRole("link", { name: "Report" }))).toBe(true);
    expect(openProjectFile).not.toHaveBeenCalled();
  });

  it("keeps the browser's own link where no panel hosts the file", () => {
    renderChatLink(CONTENT_HREF, { openFile: vi.fn() });

    expect(fireEvent.click(screen.getByRole("link", { name: "Report" }))).toBe(true);
  });
});

describe("project file tab", () => {
  beforeEach(() => {
    vi.mocked(getProjectFile).mockReset();
  });

  function renderTab() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <ProjectFileTabViewer projectId={PROJECT_ID} fileId={FILE_ID} onClose={() => undefined} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("shows the file in the viewer under its project file token", async () => {
    vi.mocked(getProjectFile).mockResolvedValue(projectFile() as never);

    renderTab();

    const viewer = await screen.findByTestId("file-viewer");
    expect(viewer).toHaveAttribute("data-conversation-id", TOKEN);
    expect(getProjectFile).toHaveBeenCalledWith(PROJECT_ID, FILE_ID);
  });

  it("shows the no-access state with a retry when the read is refused", async () => {
    vi.mocked(getProjectFile).mockRejectedValue(new ApiError("Forbidden", 403, null));

    renderTab();

    expect(await screen.findByRole("button", { name: "Retry file" })).toBeInTheDocument();
    expect(screen.queryByTestId("file-viewer")).toBeNull();
    await waitFor(() => expect(getProjectFile).toHaveBeenCalledTimes(1));
  });
});
