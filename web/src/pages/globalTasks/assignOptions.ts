import type { ProjectSummary } from "@/hooks/useConversations";
import type { GlobalTaskAgent, GlobalTaskProject } from "@/lib/globalTasksApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";

/** One entry in "Assign to": the board a task is filed on, and what it needs first. */
export interface AssignOption {
  /** The board's project id, where the task is filed. */
  id: string;
  kind: "agent" | "project";
  name: string;
  description: string;
  builtin: string | null;
  /** An agent's pixel-avatar name, when the server sent one. */
  icon?: string | null;
  /** The nav's entry for an agent, for its owner and activity line. */
  agent?: OmniAgent;
  /** An agent of the caller's whose board isn't on yet; filing turns it on first. */
  activateAgentId?: string;
  /** A project of the caller's without Factory; filing turns it on first, so its lead takes it. */
  enableFactory?: boolean;
}

export interface AssignOptions {
  agents: AssignOption[];
  projects: AssignOption[];
}

/**
 * "Assign to" offers what the sidebar lists: the caller's agents (Omni first) and shared ones,
 * then their projects, in the sidebar's order. The Tasks list only names boards that are
 * already on, so an agent or project of the caller's that isn't on yet is turned on when a
 * task is filed there. A shared one that isn't on can't be, so it's left out; a shared board
 * the caller can file on but the sidebar doesn't list follows.
 */
export function assignOptions(
  boards: { agents: GlobalTaskAgent[]; projects: GlobalTaskProject[] },
  sidebarAgents: OmniAgent[] | undefined,
  sidebarProjects: ProjectSummary[] | undefined,
): AssignOptions {
  const boardAgents = new Map(
    boards.agents.filter((agent) => agent.can_file).map((agent) => [agent.id, agent]),
  );
  const agentBoardIds = new Set([
    ...boards.agents.map((agent) => agent.id),
    ...(sidebarAgents ?? []).map((agent) => agent.project_id),
  ]);
  const agents: AssignOption[] = [];
  const listed = new Set<string>();
  for (const agent of sidebarAgents ?? []) {
    const board = boardAgents.get(agent.project_id);
    const own = !agent.shared && (agent.access ?? "owner") === "owner";
    if (!board && !own) continue;
    listed.add(agent.project_id);
    agents.push({
      id: agent.project_id,
      kind: "agent",
      name: agent.name,
      description: agent.description,
      builtin: agent.builtin,
      icon: agent.icon,
      agent,
      ...(board ? {} : { activateAgentId: agent.id }),
    });
  }
  for (const board of boardAgents.values()) {
    if (listed.has(board.id)) continue;
    agents.push({
      id: board.id,
      kind: "agent",
      name: board.name,
      description: board.description,
      builtin: board.builtin,
      icon: board.icon,
    });
  }

  const boardProjects = new Map(
    boards.projects
      .filter((project) => project.can_file && !agentBoardIds.has(project.id))
      .map((project) => [project.id, project]),
  );
  const projects: AssignOption[] = [];
  for (const project of sidebarProjects ?? []) {
    if (project.omni_agent_id || agentBoardIds.has(project.id)) continue;
    listed.add(project.id);
    projects.push({
      id: project.id,
      kind: "project",
      name: project.name,
      description: "",
      builtin: null,
      // One already on but past the Tasks list's bound needs nothing turned on.
      ...(boardProjects.has(project.id) || project.factory_enabled ? {} : { enableFactory: true }),
    });
  }
  for (const board of boardProjects.values()) {
    if (listed.has(board.id)) continue;
    projects.push({
      id: board.id,
      kind: "project",
      name: board.name,
      description: "",
      builtin: null,
    });
  }
  return { agents, projects };
}
