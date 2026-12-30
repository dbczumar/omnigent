import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArchiveRestoreIcon, Trash2Icon } from "lucide-react";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { Button } from "@/components/ui/button";
import {
  agentDestination,
  DELETED_OMNI_AGENTS_QUERY_KEY,
  getOmniAgentThread,
  listDeletedOmniAgents,
  ownsOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import { absoluteTime } from "@/lib/relativeTime";
import { readRetentionDays } from "@/lib/retentionPreferences";
import { useNavigate } from "@/lib/routing";
import { ARCHIVED_AGENTS_ENTRY } from "@/pages/settings/search/catalog/archived";
import {
  SettingsDataRegion,
  settingsRowOverlayProps,
} from "@/pages/settings/search/settingsOwnership";
import { DeleteAgentDialog } from "@/shell/DeleteAgentDialog";
import { useArchiveAgent } from "@/shell/useArchiveAgent";

/**
 * The viewer's archived agents, laid out like the archived sessions list: each row
 * reveals Delete and Unarchive on hover (always shown on touch), and the sessions'
 * retention setting marks the expired ones.
 */
export function ArchivedAgentsList() {
  const { data: agents = [], isLoading } = useQuery({
    queryKey: DELETED_OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listDeletedOmniAgents(signal),
    staleTime: 0,
  });
  const cutoff = useMemo(() => {
    const days = readRetentionDays();
    return days === null ? null : Math.floor(Date.now() / 1000) - days * 86400;
  }, []);

  if (isLoading) return <p className="text-ui text-muted-foreground">Loading…</p>;
  if (agents.length === 0) {
    return <p className="text-ui text-muted-foreground">No archived agents.</p>;
  }
  return (
    <SettingsDataRegion entry={ARCHIVED_AGENTS_ENTRY} region="agents">
      <ul className="flex flex-col gap-0.5" data-testid="archived-agents">
        {agents.map((agent) => (
          <ArchivedAgentRow key={agent.id} agent={agent} cutoff={cutoff} />
        ))}
      </ul>
    </SettingsDataRegion>
  );
}

function ArchivedAgentRow({ agent, cutoff }: { agent: OmniAgent; cutoff: number | null }) {
  const navigate = useNavigate();
  const { unarchive } = useArchiveAgent();
  const [busy, setBusy] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const archivedAt = agent.deleted_at ?? null;
  const isExpired = cutoff !== null && archivedAt !== null && archivedAt < cutoff;
  const canDelete = ownsOmniAgent(agent);

  const restore = async () => {
    setBusy(true);
    try {
      if (!(await unarchive(agent))) return;
      let conversationId: string | null = null;
      try {
        conversationId = (await getOmniAgentThread(agent.id)).conversation_id;
      } catch {
        // No thread yet; a new chat in its project starts one.
      }
      navigate(agentDestination(agent, conversationId));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li
      data-testid="archived-agent-row"
      className="group relative flex items-center gap-2 rounded-md px-3 py-2 hover:bg-muted"
    >
      <AgentAvatar icon={agent.icon} builtin={agent.builtin} size={16} className="size-4" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-ui font-medium" title={agent.name}>
          {agent.name}
        </div>
        <div className="flex items-center gap-1.5 text-sm text-muted-foreground">
          {archivedAt !== null && <span>{absoluteTime(archivedAt * 1000)}</span>}
          {isExpired && (
            <span className="rounded bg-destructive/10 px-1.5 py-0.5 text-xs font-medium text-destructive">
              Expired
            </span>
          )}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100">
        {canDelete && (
          <Button
            data-settings-row-action="delete"
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="Delete agent"
            data-testid="delete-archived-agent"
            disabled={busy}
            onClick={() => setDeleteOpen(true)}
          >
            <Trash2Icon className="size-4 text-destructive" />
          </Button>
        )}
        <Button
          data-settings-row-action="unarchive"
          type="button"
          variant="ghost"
          size="sm"
          className="gap-1.5 dark:bg-secondary dark:hover:bg-secondary/80"
          data-testid="unarchive-agent"
          disabled={busy}
          onClick={() => void restore()}
        >
          <ArchiveRestoreIcon className="size-3.5" />
          Unarchive
        </Button>
      </div>
      {deleteOpen && (
        <DeleteAgentDialog
          agent={agent}
          open
          onOpenChange={setDeleteOpen}
          overlayProps={settingsRowOverlayProps(ARCHIVED_AGENTS_ENTRY, "agents", "delete")}
        />
      )}
    </li>
  );
}
