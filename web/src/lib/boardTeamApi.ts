import { authenticatedFetch } from "./identity";
import { apiErrorFromResponse } from "./apiError";

/** One of a board's team members: the Omni Agent it hands one kind of work to. */
export interface BoardTeamMember {
  object: "project.team_member";
  kind: string;
  /** The agent's id, which is its board's project id; null when the viewer can't see it. */
  agent_id: string | null;
  name: string | null;
  description: string | null;
  added_at: number | null;
  /** False once the agent is gone or the board's owner can no longer use it. */
  available: boolean;
  can_file: boolean;
  /** On an add: false when the kind already had this member, which it keeps. */
  recorded?: boolean;
}

export function boardTeamQueryKey(projectId: string) {
  return ["factory", "board-team", projectId] as const;
}

function teamPath(projectId: string, rest = ""): string {
  return `/v1/projects/${encodeURIComponent(projectId)}/team${rest}`;
}

export async function listBoardTeam(
  projectId: string,
  signal?: AbortSignal,
): Promise<BoardTeamMember[]> {
  const res = await authenticatedFetch(teamPath(projectId), { signal });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as { data: BoardTeamMember[] }).data;
}

export async function addBoardTeamMember(
  projectId: string,
  member: { agentId: string; kind: string },
): Promise<BoardTeamMember> {
  const res = await authenticatedFetch(teamPath(projectId), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ agent_id: member.agentId, kind: member.kind }),
    retryRateLimited: true,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as BoardTeamMember;
}

/** A kind slug for an agent added by name: lowercase words joined by hyphens. */
export function teamKindFromName(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .replace(/-+$/, "")
    .slice(0, 40)
    .replace(/-+$/, "");
  return slug || "agent";
}
