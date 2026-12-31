import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon } from "lucide-react";
import { toast } from "sonner";
import { AutomationAgentPicker } from "@/components/scheduled/AutomationAgentPicker";
import { AutomationAgentIcon, type AutomationAgent } from "@/components/scheduled/automationAgents";
import {
  addBoardTeamMember,
  boardTeamQueryKey,
  listBoardTeam,
  teamKindFromName,
  type BoardTeamMember,
} from "@/lib/boardTeamApi";
import {
  agentDestination,
  listOmniAgents,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import { retryTransientErrors } from "@/lib/queryRetry";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { CHIP_CLASS } from "./ProjectHeaderChips";

/**
 * The board's team beside its title: a chip per Omni Agent it hands a kind of work to,
 * opening that agent's chat. A Manager adds one from the agent picker.
 */
export function ProjectTeamChips({
  projectId,
  canManage,
}: {
  projectId: string;
  /** Whether the viewer may add members: the owner or a Manager. */
  canManage: boolean;
}) {
  const queryClient = useQueryClient();
  const [pickerOpen, setPickerOpen] = useState(false);
  const team = useQuery({
    queryKey: boardTeamQueryKey(projectId),
    queryFn: ({ signal }) => listBoardTeam(projectId, signal),
    staleTime: 30_000,
    retry: retryTransientErrors,
  });
  const agents = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
    retry: retryTransientErrors,
  });
  const add = useMutation({
    mutationFn: (agent: OmniAgent) =>
      addBoardTeamMember(projectId, {
        agentId: agent.project_id,
        kind: teamKindFromName(agent.name),
      }),
    onSuccess: (member) => {
      if (member.recorded === false)
        toast.info(
          `${member.kind} work already goes to ${member.name ?? "another agent"}, which keeps it.`,
        );
      void queryClient.invalidateQueries({ queryKey: boardTeamQueryKey(projectId) });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "Couldn’t add it"),
  });
  const members = (team.data ?? []).filter((member) => member.available);
  const byBoard = new Map((agents.data ?? []).map((agent) => [agent.project_id, agent]));
  const memberIds = new Set(members.flatMap((member) => member.agent_id ?? []));
  const choices: AutomationAgent[] = (agents.data ?? [])
    .filter((agent) => agent.project_id !== projectId && !memberIds.has(agent.project_id))
    .map((agent) => ({
      id: agent.project_id,
      name: agent.name,
      builtin: agent.builtin,
      icon: agent.icon,
      owner: agent.owner,
      managers: agent.managers,
    }));
  if (team.isError)
    return (
      <span role="alert" className={cn(CHIP_CLASS, "text-muted-foreground")}>
        <span className="truncate">Couldn’t load the team.</span>
        <button
          type="button"
          className="underline underline-offset-2"
          onClick={() => void team.refetch()}
        >
          Try again
        </button>
      </span>
    );
  if (members.length === 0 && !(canManage && choices.length > 0)) return null;
  return (
    <div className="flex min-w-0 items-center gap-1.5" data-testid="project-team-chips">
      {members.map((member) => (
        <TeamChip
          key={member.kind}
          member={member}
          agent={member.agent_id ? byBoard.get(member.agent_id) : undefined}
        />
      ))}
      {canManage && choices.length > 0 && (
        <AutomationAgentPicker
          agents={choices}
          selectedId=""
          onSelect={(id) => {
            const agent = byBoard.get(id);
            if (agent) add.mutate(agent);
          }}
          open={pickerOpen}
          onOpenChange={setPickerOpen}
          disabled={add.isPending}
          triggerClassName="inline-flex"
        >
          <button
            type="button"
            className={cn(CHIP_CLASS, "hover:bg-muted/50")}
            aria-label="Add an agent to the team"
            data-testid="project-team-add"
          >
            <PlusIcon aria-hidden />
            <span className="truncate">Agent</span>
          </button>
        </AutomationAgentPicker>
      )}
    </div>
  );
}

function TeamChip({ member, agent }: { member: BoardTeamMember; agent: OmniAgent | undefined }) {
  const name = member.name ?? member.kind;
  const label = `${name}, team member for ${member.kind}`;
  const body = (
    <>
      {agent && <AutomationAgentIcon agent={agent} className="size-4" size={16} />}
      <span className="truncate">{name}</span>
    </>
  );
  // The viewer can open only an agent they can see; anyone else sees its name.
  if (!agent)
    return (
      <span
        className={cn(CHIP_CLASS, "max-w-48")}
        title={label}
        data-testid={`project-team-member-${member.kind}`}
      >
        {body}
      </span>
    );
  return (
    <Link
      to={agentDestination(agent, null)}
      className={cn(CHIP_CLASS, "max-w-48 pl-0.5 hover:bg-muted/50")}
      title={label}
      aria-label={label}
      data-testid={`project-team-member-${member.kind}`}
    >
      {body}
    </Link>
  );
}
