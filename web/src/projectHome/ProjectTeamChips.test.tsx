import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type { BoardTeamMember } from "@/lib/boardTeamApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { ProjectTeamChips } from "./ProjectTeamChips";

const api = vi.hoisted(() => ({
  listBoardTeam: vi.fn(),
  addBoardTeamMember: vi.fn(),
  listOmniAgents: vi.fn(),
}));

vi.mock("@/lib/boardTeamApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  listBoardTeam: api.listBoardTeam,
  addBoardTeamMember: api.addBoardTeamMember,
}));
const toasts = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast: toasts }));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  listOmniAgents: api.listOmniAgents,
}));

function agent(id: string, name: string): OmniAgent {
  return {
    object: "omni_agent",
    id,
    project_id: id,
    name,
    description: "",
    instructions: "",
    builtin: null,
    owner: "ann@example.com",
    access: "owner",
    shared: false,
  } as OmniAgent;
}

function member(agentId: string, name: string, kind: string): BoardTeamMember {
  return {
    object: "project.team_member",
    kind,
    agent_id: agentId,
    name,
    description: null,
    added_at: 1,
    available: true,
    can_file: true,
  };
}

function renderChips(canManage: boolean, folded = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ProjectTeamChips projectId="board" canManage={canManage} folded={folded} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.listOmniAgents.mockResolvedValue([
    agent("board", "Board"),
    agent("reviewer", "Code Reviewer"),
    agent("writer", "Docs Writer"),
  ]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("shows a chip per member that opens the member's chat", async () => {
  api.listBoardTeam.mockResolvedValue([
    member("reviewer", "Code Reviewer", "code-review"),
    { ...member("gone", "Gone", "deploys"), available: false },
  ]);
  renderChips(false);
  const chip = await screen.findByTestId("project-team-member-code-review");
  expect(chip).toHaveTextContent("Code Reviewer");
  expect(chip).toHaveAccessibleName("Code Reviewer, team member for code-review");
  expect(chip.getAttribute("href")).toBe("/?project=Code%20Reviewer");
  // An agent that's gone shows no chip, and a viewer without Manager access can't add.
  expect(screen.queryByTestId("project-team-member-deploys")).toBeNull();
  expect(screen.queryByTestId("project-team-add")).toBeNull();
});

it("a Manager adds an agent from the agent picker, named for its kind of work", async () => {
  api.listBoardTeam.mockResolvedValue([member("reviewer", "Code Reviewer", "code-review")]);
  api.addBoardTeamMember.mockResolvedValue(member("writer", "Docs Writer", "docs-writer"));
  renderChips(true);
  const add = await screen.findByTestId("project-team-add");
  fireEvent.pointerDown(add, { button: 0, ctrlKey: false });
  // The board's own agent and its members aren't offered.
  expect(await screen.findByTestId("task-omni-agent-option-writer")).toBeInTheDocument();
  expect(screen.queryByTestId("task-omni-agent-option-board")).toBeNull();
  expect(screen.queryByTestId("task-omni-agent-option-reviewer")).toBeNull();
  fireEvent.click(screen.getByTestId("task-omni-agent-option-writer"));
  await waitFor(() =>
    expect(api.addBoardTeamMember).toHaveBeenCalledWith("board", {
      agentId: "writer",
      kind: "docs-writer",
    }),
  );
  await waitFor(() => expect(api.listBoardTeam).toHaveBeenCalledTimes(2));
});

it("renders nothing when the team is empty and the viewer can't add", async () => {
  api.listBoardTeam.mockResolvedValue([]);
  renderChips(false);
  await waitFor(() => expect(api.listBoardTeam).toHaveBeenCalled());
  expect(screen.queryByTestId("project-team-chips")).toBeNull();
});

it("says which member keeps a kind when an add finds it already taken", async () => {
  api.listBoardTeam.mockResolvedValue([]);
  api.addBoardTeamMember.mockResolvedValue({
    ...member("reviewer", "Code Reviewer", "docs-writer"),
    recorded: false,
  });
  renderChips(true);
  fireEvent.pointerDown(await screen.findByTestId("project-team-add"), { button: 0 });
  fireEvent.click(await screen.findByTestId("task-omni-agent-option-writer"));
  await waitFor(() =>
    expect(toasts.info).toHaveBeenCalledWith(
      "docs-writer work already goes to Code Reviewer, which keeps it.",
    ),
  );
});

it("says so when the team can't load, and tries again", async () => {
  api.listBoardTeam.mockRejectedValueOnce(new ApiError("Down", 403, null));
  api.listBoardTeam.mockResolvedValue([member("reviewer", "Code Reviewer", "code-review")]);
  renderChips(false);
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t load the team.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("project-team-member-code-review")).toBeInTheDocument();
});

it("folds members past the third into a +N chip that lists them, each opening its chat", async () => {
  api.listOmniAgents.mockResolvedValue([
    agent("reviewer", "Code Reviewer"),
    agent("writer", "Docs Writer"),
    agent("a", "Tester"),
    agent("b", "Deployer"),
    agent("c", "Designer"),
  ]);
  api.listBoardTeam.mockResolvedValue([
    member("reviewer", "Code Reviewer", "code-review"),
    member("writer", "Docs Writer", "docs"),
    member("a", "Tester", "testing"),
    member("b", "Deployer", "deploys"),
    member("c", "Designer", "design"),
  ]);
  renderChips(false);
  const more = await screen.findByTestId("project-team-more");
  expect(more).toHaveTextContent("+2");
  expect(more).toHaveAccessibleName("2 more team members");
  expect(more).toHaveAttribute("title", "Deployer, Designer");
  expect(screen.getByTestId("project-team-member-testing")).toBeInTheDocument();
  expect(screen.queryByTestId("project-team-member-deploys")).toBeNull();
  fireEvent.click(more);
  const folded = await screen.findByRole("dialog", { name: "More team members" });
  expect(
    within(folded).getByRole("link", { name: "Deployer, team member for deploys" }),
  ).toHaveAttribute("href", "/?project=Deployer");
  expect(within(folded).getByTestId("project-team-member-design")).toBeInTheDocument();
  // Each member chip stays capped and truncates, keeping its full name in its hover.
  const chip = screen.getByTestId("project-team-member-code-review");
  expect(chip).toHaveClass("max-w-40");
  expect(chip).toHaveAttribute("title", "Code Reviewer, team member for code-review");
});

it("gives each chip a phone-sized hit area without growing it", async () => {
  api.listBoardTeam.mockResolvedValue([member("reviewer", "Code Reviewer", "code-review")]);
  renderChips(true);
  expect(await screen.findByTestId("project-team-member-code-review")).toHaveClass(
    "mobile-hit-area",
    "h-6",
  );
  expect(screen.getByTestId("project-team-add")).toHaveClass("mobile-hit-area", "h-6");
});

it("keeps member chips whole, at their natural width", async () => {
  api.listBoardTeam.mockResolvedValue([member("reviewer", "Code Reviewer", "code-review")]);
  renderChips(false);
  expect(await screen.findByTestId("project-team-member-code-review")).toHaveClass("shrink-0");
  expect(screen.queryByTestId("project-team-all")).toBeNull();
});

it("folded, shows the whole team as one chip that lists everyone", async () => {
  api.listBoardTeam.mockResolvedValue([
    member("reviewer", "Code Reviewer", "code-review"),
    member("writer", "Docs Writer", "docs"),
  ]);
  api.listOmniAgents.mockResolvedValue([
    agent("board", "Board"),
    agent("reviewer", "Code Reviewer"),
    agent("writer", "Docs Writer"),
    agent("tester", "Test Runner"),
  ]);
  renderChips(true, true);
  const all = await screen.findByTestId("project-team-all");
  expect(all).toHaveAccessibleName("Team: 2 members");
  expect(screen.queryByTestId("project-team-member-code-review")).toBeNull();
  // Adding an agent stays beside the folded chip.
  expect(await screen.findByTestId("project-team-add")).toBeInTheDocument();
  fireEvent.click(all);
  const list = await screen.findByRole("dialog", { name: "Team members" });
  expect(
    within(list).getByRole("link", { name: "Docs Writer, team member for docs" }),
  ).toBeVisible();
  expect(within(list).getByTestId("project-team-member-code-review")).toBeInTheDocument();
});
